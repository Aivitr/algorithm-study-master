"""生成待审建议。ModelError.code 交给主流程记录，失败不降级为可发送文本。"""

import json
import os
import re
from dataclasses import fields

from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig, ModelError
from gca_engine.engagement.multimodal.prompts.hint import _render
from gca_engine.engagement.multimodal.protocols import HintOutput, MultimodalResult
from gca_engine.schemas import SIX_METRICS

from .hint_evaluation import (
    _anonymizer,
    _evaluate_sent,
    _get,
    _id,
    _in_scope,
    _turns,
    collect_cognitive,
)

_PERSONAL = {"low_participation", "cognitive_deepening"}
_DIMENSIONS = {
    "emotional": "emotion_result",
    "behavioral": "behavior_result",
    "cognitive": "cognitive_result",
}


def _metrics(ctx, aliases):
    metrics = _get(ctx, "gca_metrics") or {}
    if not _in_scope(ctx, metrics) or metrics.get("status") != "success":
        return {}

    # 只裁剪已有数值，不重算。丢弃 metadata、日志和自由文本。
    def numeric(values, allowed):
        return {k: v for k, v in values.items() if k in allowed and type(v) in (float, int)}

    result = {k: metrics[k] for k in ("meeting_id", "status") if k in metrics}
    result["group_metrics"] = {
        k: numeric(v, {"mean", "min", "max", "std", "count"})
        for k, v in (metrics.get("group_metrics") or {}).items()
        if k in SIX_METRICS and isinstance(v, dict)
    }
    result["student_metrics"] = {
        aliases[str(k)]: numeric(v, SIX_METRICS)
        for k, v in (metrics.get("student_metrics") or {}).items()
        if str(k) in aliases and isinstance(v, dict)
    }
    return result


def _dimensions(ctx, aliases, target, clean, turns, evidence):
    originals = {(_id(_get(row, "student_id")), _get(row, "text")) for row in turns}
    outputs = {key: {} for key in _DIMENSIONS.values()}
    # 已挂载的三维结果由 with_multimodal_evidence 按会议、目标及窗口筛选。
    # 保留候选的证据范围，未挂载时才读取上下文。
    results = _get(ctx, "dimension_results", ()) or ()
    if "multimodal" in evidence:
        results = (
            {"student_id": raw.get("student_id"), "dimensions": {raw["dimension"]: raw}}
            for raw in evidence["multimodal"] or ()
            if isinstance(raw, dict) and raw.get("dimension") in _DIMENSIONS
        )
    for result in results:
        sid = _id(_get(result, "student_id"))
        if not _in_scope(ctx, result) or sid not in aliases or (target and sid != target):
            continue
        for dimension, key in _DIMENSIONS.items():
            raw = (_get(result, "dimensions") or {}).get(dimension)
            if not raw or _get(raw, "student_id") != sid or _get(raw, "dimension") != dimension:
                continue
            try:
                envelope = MultimodalResult.from_dict(raw).to_dict()
            except (TypeError, ValueError):
                continue
            if envelope["status"] != "success" or not envelope["evidence"]:
                continue
            if dimension == "cognitive" and any(
                (sid, item["original_text"]) not in originals for item in envelope["evidence"]
            ):
                continue
            envelope["student_id"] = aliases[sid]
            envelope["analysis"] = clean(envelope["analysis"])
            envelope["evidence"] = clean(envelope["evidence"])
            outputs[key][sid] = envelope
    return {key: list(items.values()) for key, items in outputs.items()}


def _details(scene, evidence):
    keys = {
        "discussion_stall": {"silence_seconds": "silence_seconds"},
        "low_participation": {
            "self_utterances": "self_utterances",
            "peer_utterances_mean": "peer_utterances_mean",
        },
        "no_interaction": {
            "group_responsivity": "group_responsivity",
            "responsivity_threshold": "threshold",
            "speaker_count": "speaker_count",
        },
        "off_topic": {"relevance_scores": "scores"},
        "cognitive_deepening": {},
    }[scene]
    result = {}
    for name, key in keys.items():
        value = evidence.get(key)
        if type(value) in (int, float) or (
            isinstance(value, list) and all(type(v) in (int, float) for v in value)
        ):
            result[name] = value
    return result


def _cognitive_context(ctx, target, turns, candidate, history, clean):
    number = _get(candidate, "round_number", 1)
    ids = {_id(i) for i in _get(candidate, "evidence_ids", ()) or ()}
    context = {"round": number}
    strategy = None
    if number == 2:
        first = next(
            (
                h
                for h in history
                if _get(h, "id") == _get(candidate, "parent_hint_id")
                and _get(h, "round_number") == 1
                and _get(h, "hint_type") == "cognitive_deepening"
                and _id(_get(h, "target_user_id")) == target
            ),
            None,
        )
        status = _get(first, "evaluation_status")
        if status not in ("partial", "unresolved"):
            raise ModelError("insufficient_evidence")
        _, strategy, response_ids = _evaluate_sent(first, ctx, assessment=status)
        if strategy not in ("deepen", "retry_easier") or (ids and ids != set(response_ids)):
            raise ModelError("insufficient_evidence")
        ids = set(response_ids)
        context.update(previous_hint=clean(_get(first, "text")), evaluation_result=status)
    labels = {
        _id(_get(r, "utterance_id")): _get(r, "cognitive_types")
        for r in collect_cognitive(ctx, target)
    }
    own = []
    for turn in turns:
        uid = _id(_get(turn, "utterance_id"))
        if _id(_get(turn, "student_id")) != target or (ids and uid not in ids):
            continue
        if number == 1 and uid not in labels:
            continue
        own.append({"text": clean(_get(turn, "text")), "cognitive_types": labels.get(uid, [])})
    if not own:
        raise ModelError("insufficient_evidence")
    context["target_utterances"] = own[-10:]
    return context, strategy


def _build(candidate, ctx):
    scene = _get(candidate, "hint_type")
    target = _id(_get(candidate, "target_user_id"))
    kind = "student" if scene in _PERSONAL else "group"
    number = _get(candidate, "round_number", 1)
    parent = _get(candidate, "parent_hint_id")
    reason = _get(candidate, "trigger_reason")
    if (
        not _in_scope(ctx, candidate)
        or not _id(_get(candidate, "meeting_id"))
        or _get(candidate, "target_type") != kind
        or bool(target) != (kind == "student")
        or (target and target == _id(_get(ctx, "teacher_id")))
        or _get(candidate, "data_status", "ok") != "ok"
        or not isinstance(reason, str)
        or not reason.strip()
        or type(number) is not int
        or number not in (1, 2)
        or (number == 1 and parent is not None)
        or (number == 2 and (not parent or scene != "cognitive_deepening"))
    ):
        raise ModelError("invalid_input")

    turns = _turns(ctx)
    topic = _get(ctx, "discussion_topic")
    if not turns or (scene == "off_topic" and not (isinstance(topic, str) and topic.strip())):
        raise ModelError("insufficient_evidence")
    aliases, clean = _anonymizer(ctx, turns, target)
    safe_reason = clean(reason)
    if target.isdecimal():
        safe_reason = re.sub(
            rf"(窗口内\s*|学生\s*|学号\s*){target}(?!\d)",
            lambda m: m[1] + aliases[target],
            safe_reason,
        )
    evidence = _get(candidate, "evidence") or {}
    context = _details(scene, evidence)
    if target:
        context["target_student"] = aliases[target]
    context["utterances"] = [
        {"student_id": aliases[_id(_get(t, "student_id"))], "text": clean(_get(t, "text"))}
        for t in turns[-10:]
    ]
    history = [
        h
        for h in _get(ctx, "hint_history", ()) or ()
        if _in_scope(ctx, h)
        and _get(h, "status") == "sent"
        and isinstance(_get(h, "text"), str)
        and _get(h, "text").strip()
        and (
            (_get(h, "target_type") == "group" and not _get(h, "target_user_id"))
            or (target and _id(_get(h, "target_user_id")) == target)
        )
    ]
    strategy = None
    if scene == "cognitive_deepening":
        details, strategy = _cognitive_context(ctx, target, turns, candidate, history, clean)
        context.update(details)
    return _render(
        scene,
        kind,
        strategy,
        context,
        group_id=_id(_get(candidate, "meeting_id")),
        discussion_topic=clean(topic),
        stage=clean(_get(ctx, "stage") or "讨论中"),
        trigger_reason=[safe_reason],
        gca_metrics=_metrics(ctx, aliases),
        recent_hints=[clean(_get(h, "text")) for h in history],
        **_dimensions(ctx, aliases, target, clean, turns, evidence),
    )


def build_hint_prompt(candidate, ctx):
    try:
        return _build(candidate, ctx)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ModelError("invalid_input") from None


def build_hint_client() -> ModelClient | None:
    """按环境变量构建提示模型客户端；未配置 base_url 时返回 None（授权未就绪）。

    生成与评估共用同一客户端：调度器每轮构建一次并显式注入，避免各函数各自
    用默认配置、口径不一致（评估侧必须显式注入 client，否则永远走不到模型路径）。
    """
    base_url = os.getenv("GCA_MODEL_BASE_URL", "").strip()
    if not base_url:
        return None
    return ModelClient(
        ModelConfig(
            "qwen3.8-flash",
            base_url,
            "GCA_MODEL_API_KEY",
            max_images=0,
            temperature=0,
        )
    )


def generate_hint(candidate, ctx, *, client: ModelClient | None = None) -> HintOutput:
    system, user = build_hint_prompt(candidate, ctx)
    if client is None:
        client = build_hint_client()
        if client is None:
            raise ModelError("invalid_config")
    try:
        raw = client.complete_json(
            system, user, required_fields=tuple(f.name for f in fields(HintOutput))
        )
    except ModelError:
        raise
    except TimeoutError:
        raise ModelError("timeout") from None
    except Exception:
        raise ModelError("connection_error") from None
    try:
        out = HintOutput.from_dict(raw)
    except (TypeError, ValueError):
        raise ModelError("invalid_output") from None
    if out.status == "generated":
        content = out.hint_content.strip()
        if (
            out.target != _get(candidate, "target_type")
            or out.trigger_reason != json.loads(user)["trigger_reason"]
            or not 30 <= len(content) <= 80
            or len(out.hint_content) > 80
            or len(re.findall(r"[？?]", content)) > 1
            or re.search(
                r"S\d+|阈值|回应度|相关度评分|浅层认知|参与不足|overall_responsivity", content
            )
            or any(
                _get(row, k) and str(_get(row, k)) in content
                for row in _get(ctx, "utterances", ())
                if _in_scope(ctx, row)
                for k in ("student_name", "speaker_name", "name")
            )
        ):
            raise ModelError("invalid_output")
        out.trigger_reason = [_get(candidate, "trigger_reason")]
    return out
