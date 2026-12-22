"""认知证据与两轮决策。暂定模型判定仅供显式调用，未接入调度。"""

import json
import re
from collections.abc import Mapping
from datetime import datetime
from math import isfinite

from gca_engine.engagement.hint_contracts import HintEvaluation
from gca_engine.engagement.multimodal.client import ModelClient, ModelError
from gca_engine.engagement.multimodal.prompts.hint import EVALUATION_PROMPT
from gca_engine.engagement.multimodal.protocols import COGNITIVE_TYPES
from gca_engine.engagement.protocols import HintCandidate


def _get(row, key, default=None):
    return row.get(key, default) if isinstance(row, Mapping) else getattr(row, key, default)


def _id(value):
    return str(value).strip() if value is not None else ""


def _in_scope(ctx, row):
    # 无轮次标记时依赖上游只提供本轮数据。
    meeting = _id(_get(ctx, "meeting_id"))
    if not meeting or _id(_get(row, "meeting_id", meeting)) != meeting:
        return False
    current = _get(ctx, "round_id")
    return _id(_get(row, "round_id", current)) == _id(current)


def _valid_time(value):
    return isinstance(value, datetime) or (
        type(value) in (float, int) and isfinite(value) and value >= 0
    )


def _unique(rows, key):
    indexed = {}
    conflicts = set()
    for row in rows:
        uid = _id(_get(row, key))
        if uid and indexed.setdefault(uid, row) != row:
            conflicts.add(uid)
    return [row for uid, row in indexed.items() if uid not in conflicts]


def _turns(ctx):
    rows = (row for row in _get(ctx, "utterances", ()) or () if _in_scope(ctx, row))
    turns = []
    for row in _unique(rows, "utterance_id"):
        text = _get(row, "text")
        sid = _id(_get(row, "student_id"))
        role = _get(row, "speaker_role", _get(row, "role", "student"))
        if (
            sid
            and sid != _id(_get(ctx, "teacher_id"))
            and str(role).lower() == "student"
            and not _get(row, "is_teacher")
            and _get(row, "is_valid", True)
            and isinstance(text, str)
            and text.strip()
            and _valid_time(_get(row, "timestamp"))
        ):
            turns.append(row)
    return sorted(turns, key=lambda row: _get(row, "timestamp"))


def collect_cognitive(ctx, student_id):
    """只保留可按本人发言 ID 关联、带有效标签的成功记录，按发言顺序返回。"""
    sid = _id(student_id)
    results = (
        r
        for r in _get(ctx, "cognitive_results", ()) or ()
        if _in_scope(ctx, r) and _id(_get(r, "student_id")) == sid
    )
    by_id = {}
    for r in _unique(results, "utterance_id"):
        labels = _get(r, "cognitive_types")
        if (
            _get(r, "status") == "success"
            and isinstance(labels, (list, tuple))
            and labels
            and all(label in COGNITIVE_TYPES for label in labels)
            and _get(r, "evidence", True)
        ):
            by_id[_id(_get(r, "utterance_id"))] = r
    return [
        by_id[uid]
        for row in _turns(ctx)
        if _id(_get(row, "student_id")) == sid and (uid := _id(_get(row, "utterance_id"))) in by_id
    ]


def _responses(ctx, student_id, sent_at):
    """sent_at 须与发言起始时间同一时间轴。先取前三条，再关联认知，不能跳过未分析的发言。"""
    if not _valid_time(sent_at):
        raise ValueError("需要实际发送时间")
    try:
        return [
            row
            for row in _turns(ctx)
            if _id(_get(row, "student_id")) == _id(student_id) and _get(row, "timestamp") > sent_at
        ][:3]
    except TypeError:
        raise ValueError("发送时间与发言时间须先统一时间轴") from None


_ACTIONS = {
    "resolved": "end",
    "partial": "deepen",
    "unresolved": "retry_easier",
    "insufficient": "stop",
    "not_required": "end",
}


def _next_action(round_number, status):
    if type(round_number) is not int or round_number not in (1, 2) or status not in _ACTIONS:
        raise ValueError("未知轮次或评估状态")
    action = _ACTIONS[status]
    return "end" if round_number == 2 and action in ("deepen", "retry_easier") else action


def _evaluate_sent(hint, later_ctx, *, assessment=None, final=False):
    """返回内部决策与证据，三条齐备且未提供判定时保留待评估状态。"""
    if (
        _get(hint, "status") != "sent"
        or not _id(_get(hint, "meeting_id"))
        or not _in_scope(later_ctx, hint)
        or _get(hint, "target_type", "student") != "student"
        or _get(hint, "hint_type") != "cognitive_deepening"
        or not _id(_get(hint, "target_user_id"))
    ):
        raise ValueError("需要本轮实际发送的个人认知提示")
    number = _get(hint, "round_number")
    parent = _get(hint, "parent_hint_id")
    if (
        type(number) is not int
        or number not in (1, 2)
        or (number == 1 and parent is not None)
        or (number == 2 and (not parent or parent == _get(hint, "id")))
    ):
        raise ValueError("无效轮次或首轮关联")
    if number == 2 and _get(later_ctx, "hint_history"):
        first = next(
            (
                row
                for row in _get(later_ctx, "hint_history")
                if _get(row, "id") == parent and _in_scope(later_ctx, row)
            ),
            None,
        )
        if (
            _get(first, "round_number") != 1
            or _get(first, "status") != "sent"
            or _get(first, "hint_type") != "cognitive_deepening"
            or _id(_get(first, "target_user_id")) != _id(_get(hint, "target_user_id"))
        ):
            raise ValueError("首轮记录与追问不匹配")
    rows = _responses(later_ctx, _get(hint, "target_user_id"), _get(hint, "sent_at"))
    ids = [_id(_get(row, "utterance_id")) for row in rows]
    if len(ids) < 3:
        if not final:
            return None, None, ids
        assessment = "insufficient"
    elif assessment is None:
        return None, None, ids
    elif assessment == "insufficient":
        raise ValueError("已有三条有效发言")
    return assessment, _next_action(number, assessment), ids


def _followup(original, evaluation):
    """仅准备可确定的二轮参数。候选构造、窗口和去重键等正式契约。"""
    hint_id = _get(original, "id")
    if (
        not hint_id
        or _get(original, "status") != "sent"
        or not _valid_time(_get(original, "sent_at"))
        or _get(original, "hint_type") != "cognitive_deepening"
        or not _id(_get(original, "target_user_id"))
        or _get(original, "parent_hint_id") is not None
        or _get(original, "round_number") != 1
        or _get(evaluation, "round_number") != 1
        or _get(evaluation, "hint_id") != hint_id
    ):
        return None
    status = _get(evaluation, "evaluation_status")
    evidence = _get(evaluation, "evidence_ids")
    if not isinstance(evidence, (list, tuple)):
        return None
    ids = [_id(uid) for uid in evidence]
    if (
        status not in ("partial", "unresolved")
        or len(ids) != 3
        or not all(ids)
        or len(set(ids)) != 3
    ):
        return None
    action = _next_action(1, status)
    if _get(evaluation, "next_action") != action:
        return None
    return 2, hint_id, action


def _anonymizer(ctx, turns, target):
    aliases = {}
    if target:
        aliases[target] = "S1"
    names = {}
    for row in _get(ctx, "utterances", ()) or ():
        if _in_scope(ctx, row):
            for key in ("student_name", "speaker_name", "name"):
                if name := _id(_get(row, key)):
                    names[name] = "某人"
    for row in turns:
        sid = _id(_get(row, "student_id"))
        alias = aliases.setdefault(sid, f"S{len(aliases) + 1}")
        for key in ("student_name", "speaker_name", "name"):
            if name := _id(_get(row, key)):
                names[name] = alias

    identities = names | {sid: a for sid, a in aliases.items() if not sid.isdecimal()}
    pattern = (
        re.compile(
            "|".join(
                re.escape(k) if k in names else rf"(?<![A-Za-z0-9_]){re.escape(k)}(?![A-Za-z0-9_])"
                for k in sorted(identities, key=len, reverse=True)
            )
        )
        if identities
        else None
    )

    def clean(value):
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, str):
            if pattern:
                value = pattern.sub(lambda m: identities[m[0]], value)
            return re.sub(
                r"(学生|学号|同学)(\s*)([0-9]+)",
                lambda m: m[1] + m[2] + aliases.get(m[3], "某人"),
                value,
            )
        return value

    return aliases, clean


def _assess_responses(hint, ctx, *, client: ModelClient, final=False):
    """暂定方案。返回决策、三条窗口 ID、理由和引用 ID，仅供内部验证。

    业务层未注入客户端时不会运行。未到期且不足三条时等待，模型异常向上抛出。
    """
    status, action, ids = _evaluate_sent(hint, ctx, final=final)
    if len(ids) < 3:
        return status, action, ids, "有效发言不足三条", []
    # HintLog.text 是确认发送后的正文，忽略 original_text 中的生成草稿。
    body = _get(hint, "text")
    if not isinstance(body, str) or not body.strip():
        return None, None, ids, "缺少实际发送正文", []
    sid = _id(_get(hint, "target_user_id"))
    turns = _turns(ctx)
    _, clean = _anonymizer(ctx, turns, sid)
    labels = {
        _id(_get(row, "utterance_id")): _get(row, "cognitive_types")
        for row in collect_cognitive(ctx, sid)
    }
    originals = {_id(_get(row, "utterance_id")): _get(row, "text") for row in turns}
    replies = [
        dict(turn=i, text=clean(originals[uid]), cognitive_types=labels.get(uid, []))
        for i, uid in enumerate(ids, 1)
    ]
    payload = {"hint": clean(body), "responses": replies}
    for key in ("guidance_goal", "expected_response"):
        value = _get(hint, key)
        if isinstance(value, str) and value.strip():
            payload[key] = clean(value)
    required = ("status", "reason", "citations")
    try:
        raw = client.complete_json(
            EVALUATION_PROMPT, json.dumps(payload, ensure_ascii=False), required_fields=required
        )
    except ModelError:
        raise
    except TimeoutError:
        raise ModelError("timeout") from None
    except Exception:
        raise ModelError("connection_error") from None
    if not isinstance(raw, dict) or set(raw) != set(required):
        raise ModelError("invalid_output")
    status, reason, citations = (raw[key] for key in required)
    if (
        status not in (None, "resolved", "partial", "unresolved")
        or not isinstance(reason, str)
        or not reason.strip()
        or not isinstance(citations, list)
        or bool(citations) != (status is not None)
    ):
        raise ModelError("invalid_output")
    cited = []
    for citation in citations:
        if not isinstance(citation, dict) or set(citation) != {"turn", "quote"}:
            raise ModelError("invalid_output")
        index, quote = citation["turn"], citation["quote"]
        if (
            type(index) is not int
            or not 1 <= index <= 3
            or not isinstance(quote, str)
            or not quote.strip()
            or quote not in replies[index - 1]["text"]
        ):
            raise ModelError("invalid_output")
        uid = ids[index - 1]
        if uid not in cited:
            cited.append(uid)
    action = _next_action(_get(hint, "round_number"), status) if status else None
    return status, action, ids, clean(reason.strip()), cited


# ── 正式出口：评估结果与二轮候选（映射到岳柔的 HintEvaluation / HintCandidate）──

_REASON_TEXT = {
    "resolved": "已充分回应要求",
    "partial": "已回应部分要求，仍缺关键理由或例子",
    "unresolved": "原文清楚但未回应具体要求",
    "insufficient": "后续有效发言不足三条",
    "not_required": "非认知场景无需认知评估",
}

# 二轮触发原因（暂定：由评估结果反推，待岳柔确认正式口径）
_FOLLOWUP_REASON = {
    "deepen": "该生对首轮追问回应不充分，需继续深化",
    "retry_easier": "该生未回应首轮追问要求，降低难度重试",
}


def _as_hint_id(value):
    """把 hint 记录 id 规范成正整数；非正数 / 非法值抛 ValueError。"""
    if isinstance(value, bool):
        raise ValueError("hint_id 必须是正整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError("hint_id 必须是正整数") from None


def evaluate_hint_effect(hint, later_ctx, *, client=None, assessment=None, final=False):
    """正式出口一：把一次已发送提示的评估结果映射为 HintEvaluation。

    - 非认知场景：无需评估 → not_required / end（round_number 取 hint 的值，缺省 1）。
    - 认知场景：复用 _evaluate_sent 收集本人后续三条有效发言；未收齐且未截止时
      返回 None（等待，不写终态）。收齐后用显式 assessment 或注入的 client 判定，
      映射为 HintEvaluation。模型路径必须显式注入 client。
    """
    if _get(hint, "hint_type") != "cognitive_deepening":
        if _get(hint, "status") != "sent" or not _id(_get(hint, "meeting_id")):
            raise ValueError("需要实际发送的提示记录")
        return HintEvaluation(
            hint_id=_as_hint_id(_get(hint, "id")),
            round_number=_get(hint, "round_number", 1),
            evaluation_status="not_required",
            evaluation_reason=_REASON_TEXT["not_required"],
            evidence_ids=[],
            next_action="end",
        )

    if assessment is not None:
        status, action, ids = _evaluate_sent(hint, later_ctx, assessment=assessment, final=final)
        if status is None:
            return None
        return HintEvaluation(
            hint_id=_as_hint_id(_get(hint, "id")),
            round_number=_get(hint, "round_number"),
            evaluation_status=status,
            evaluation_reason=_REASON_TEXT[status],
            evidence_ids=ids,
            next_action=action,
        )

    probe, probe_action, ids = _evaluate_sent(hint, later_ctx, final=final)
    if probe is not None:
        # 规则已定终态：final=True 且不足三条 → insufficient（无需模型）。
        return HintEvaluation(
            hint_id=_as_hint_id(_get(hint, "id")),
            round_number=_get(hint, "round_number"),
            evaluation_status=probe,
            evaluation_reason=_REASON_TEXT[probe],
            evidence_ids=ids,
            next_action=probe_action,
        )
    if len(ids) < 3:
        return None  # 未收齐且未截止：等待，不写终态
    if client is None:
        raise ValueError("模型评估需显式注入 ModelClient")
    status, action, ids, reason, _cited = _assess_responses(
        hint, later_ctx, client=client, final=final
    )
    if status is None:
        return None
    return HintEvaluation(
        hint_id=_as_hint_id(_get(hint, "id")),
        round_number=_get(hint, "round_number"),
        evaluation_status=status,
        evaluation_reason=reason,
        evidence_ids=ids,
        next_action=action,
    )


def build_followup_candidate(original, evaluation, *, now_second=None):
    """正式出口二：首轮 partial/unresolved 时构造二轮候选，否则返回 None。

    复用 _followup 的校验（首轮 sent、父子关系、三条互异证据、动作一致），产出
    真实 HintCandidate：round_number=2、parent_hint_id=首轮 id、evidence_ids 取
    评估的三条窗口 id。

    暂定（待岳柔确认口径）：window/generated_at 用 now_second（未传时退回首轮
    window 的 end_second，再缺省 0）；dedupe_key 加 :round2:{parent} 后缀以区别于
    首轮键；trigger_reason 由 next_action 反推；evidence 只放本次评估的真实结果，
    不编造二轮认知标签。
    """
    followup = _followup(original, evaluation)
    if followup is None:
        return None
    _, raw_parent, action = followup
    parent = _as_hint_id(raw_parent)
    meeting_id = _id(_get(original, "meeting_id"))
    target = _id(_get(original, "target_user_id"))
    status = _get(evaluation, "evaluation_status")
    ids = [_id(uid) for uid in _get(evaluation, "evidence_ids")]

    now = now_second
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not isfinite(float(now)):
        now = None
    if now is None:
        orig_window = _get(original, "window")
        end = _get(orig_window, "end_second") if isinstance(orig_window, Mapping) else None
        if isinstance(end, (int, float)) and not isinstance(end, bool) and isfinite(float(end)):
            now = float(end)
    if now is None:
        now = 0.0
    now = float(now)
    if now < 0:
        raise ValueError("now_second 必须是 >= 0 的有限数字")

    return HintCandidate(
        meeting_id=meeting_id,
        hint_type="cognitive_deepening",
        target_type="student",
        target_user_id=target,
        window={"start_second": max(0.0, now - 300.0), "end_second": now},
        trigger_reason=_FOLLOWUP_REASON[action],
        evidence={
            "evaluation_status": status,
            "next_action": action,
            "parent_hint_id": parent,
        },
        data_status="ok",
        generated_at=now,
        dedupe_key=f"cognitive_deepening:{meeting_id}:student:{target}:round2:{parent}",
        evidence_ids=ids,
        round_number=2,
        parent_hint_id=parent,
    )
