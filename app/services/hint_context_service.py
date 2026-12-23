"""Hint 检测数据接入：把一次检测需要的全部数据装进 HintContext。

成员一（岳柔）负责。字段口径见 docs/multimodal_hint_design_next.md §3.1。

- 量化 GCA：analyze_meeting_metrics(meeting_id, db) → gca_metrics（原样，不改名）。
- 三维定性：dimension_results 由调用方传入（analyze_multimodal() 的返回），
  本模块把里面的认知标签按发言原文匹配回 utterance（cognitive_results）。
- 没有数据就给空值：缺哪类只影响依赖它的场景，不抛异常。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import HintLog, Meeting, Transcript, User
from app.realtime.registry import manager
from app.services.engagement_service import build_utterances
from app.services.gca_service import analyze_meeting_metrics
from gca_engine.engagement.hint_contracts import RELEVANCE_STATUSES, HintContext


def online_member_ids(meeting_id: int, db: Session) -> list[str]:
    """把 WS 连接名映射成 User.id 字符串；教师排除，无学生在线时返回空列表。

    （原在 hint_candidate_service，为让 hint_context_service 不反向依赖它而移到这里；
    hint_candidate_service 里仍 re-export 同名函数，旧 import 不受影响。）
    """
    names = {str(name) for name in manager.get_online_members(meeting_id)}
    if not names:
        return []

    users = db.query(User).filter(or_(User.username.in_(names), User.student_id.in_(names))).all()
    return sorted({str(user.id) for user in users if user.role != "teacher"})


def _relevance_status(row: Transcript) -> str:
    """相关度评分是否有效：valid / missing / invalid。

    - 有 relevance_status 列（陈虹宇加）且取值合法 → 直接用。
    - 列还没落地（或为 NULL）→ 兼容旧约定：relevance_score > 0 才算评过；
      0 / None 都当「没评上」（历史约定：0 表示尚未打分）。
    """
    raw = getattr(row, "relevance_status", None)
    if isinstance(raw, str) and raw.strip() in RELEVANCE_STATUSES:
        return raw.strip()
    score = getattr(row, "relevance_score", None)
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return "missing"
    return "valid" if score > 0 else "missing"


def _number_or_none(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _utterance_dict(utterance: Any, row: Transcript | None) -> dict:
    score = _number_or_none(getattr(row, "relevance_score", None)) if row is not None else None
    status = _relevance_status(row) if row is not None else "missing"
    return {
        "utterance_id": str(utterance.utterance_id),
        "student_id": str(utterance.speaker_id),
        "text": str(utterance.text),
        "timestamp": float(utterance.timestamp),
        "end_time": utterance.end_time,
        "relevance_score": score,
        "relevance_status": status,
    }


def _cognitive_results(dimension_results: list[dict] | None, utterances: list[dict]) -> list[dict]:
    """把三维结果里的认知证据匹配回 utterance，产出 cognitive_results。

    认知 envelope.evidence 每项有 original_text / cognitive_type / description；
    按「同一学生 + 原文完全一致且唯一」匹配到发言。匹配不上的不猜。
    """
    results: list[dict] = []
    for item in dimension_results or []:
        if not isinstance(item, dict):
            continue
        dimensions = item.get("dimensions")
        if not isinstance(dimensions, dict):
            continue
        cognitive = dimensions.get("cognitive")
        if not isinstance(cognitive, dict) or cognitive.get("status") != "success":
            continue
        student_id = str(cognitive.get("student_id") or item.get("student_id") or "")
        evidence = cognitive.get("evidence")
        if not student_id or not isinstance(evidence, list):
            continue

        matched: dict[str, dict] = {}
        for part in evidence:
            if not isinstance(part, dict):
                continue
            original_text = part.get("original_text")
            cognitive_type = part.get("cognitive_type")
            if not isinstance(original_text, str) or not isinstance(cognitive_type, str):
                continue
            candidates = [
                u
                for u in utterances
                if u["student_id"] == student_id and u["text"] == original_text
            ]
            if len(candidates) != 1:
                continue  # 找不到 / 有歧义 → 不猜
            uid = candidates[0]["utterance_id"]
            bucket = matched.setdefault(
                uid,
                {
                    "student_id": student_id,
                    "utterance_id": uid,
                    "cognitive_types": [],
                    "description": "",
                    "status": "success",
                },
            )
            if cognitive_type not in bucket["cognitive_types"]:
                bucket["cognitive_types"].append(cognitive_type)
            description = part.get("description")
            if isinstance(description, str) and description.strip():
                bucket["description"] = (
                    f"{bucket['description']}；{description.strip()}"
                    if bucket["description"]
                    else description.strip()
                )
        results.extend(matched.values())
    return results


def _default_now(meeting: Meeting, utterances: list[Any]) -> float:
    if meeting.started_at is not None:
        return max(0.0, (datetime.now() - meeting.started_at).total_seconds())
    points = [
        float(u.end_time) if u.end_time is not None else float(u.timestamp) for u in utterances
    ]
    return max(points, default=0.0)


def _hint_history(db: Session, meeting_id: int, meeting: Meeting, limit: int = 100) -> list[dict]:
    rows = (
        db.query(HintLog)
        .filter(HintLog.meeting_id == meeting_id)
        .order_by(HintLog.id.desc())
        .limit(limit)
        .all()
    )
    history: list[dict] = []
    for row in reversed(rows):
        # sent_at 存墙钟时间，这里换算成课堂相对秒，与 utterance.timestamp 同一零点，
        # 供二轮 _cognitive_context 重算首轮证据（_evaluate_sent → _responses）使用。
        sent_at = None
        if row.sent_at is not None and meeting.started_at is not None:
            sent_at = (row.sent_at - meeting.started_at).total_seconds()
        history.append(
            {
                "id": row.id,
                "meeting_id": str(row.meeting_id),
                "hint_type": row.hint_type,
                "target_type": row.target_type,
                "target_user_id": row.target_user_id,
                "status": row.status,
                "dedupe_key": row.dedupe_key,
                "text": row.text,
                "round_number": row.round_number,
                "parent_hint_id": row.parent_hint_id,
                "evaluation_status": row.evaluation_status,
                "sent_at": sent_at,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return history


def build_hint_context(
    db: Session,
    meeting_id: int,
    now: float | None = None,
    *,
    dimension_results: list[dict] | None = None,
) -> HintContext | None:
    """组装一次 Hint 检测的输入快照；课堂不存在返回 None。

    ``now`` 是课堂相对秒数；不传时按 meeting.started_at 现算（没有 started_at
    就取最后一条发言的结束时间）。``dimension_results`` 是 analyze_multimodal()
    的返回（每个学生一份）；暂未接入时传 None → 相关场景自动跳过。
    """
    meeting, utterances = build_utterances(meeting_id, db)
    if meeting is None:
        return None
    if now is None:
        now = _default_now(meeting, utterances)

    transcript_ids: list[int] = []
    for utterance in utterances:
        try:
            transcript_ids.append(int(utterance.utterance_id))
        except (TypeError, ValueError):
            continue
    rows = (
        db.query(Transcript).filter(Transcript.id.in_(transcript_ids)).all()
        if transcript_ids
        else []
    )
    by_id = {str(row.id): row for row in rows}
    utterance_dicts = [
        _utterance_dict(utterance, by_id.get(str(utterance.utterance_id)))
        for utterance in utterances
    ]

    try:
        gca_metrics = analyze_meeting_metrics(meeting_id, db) or {}
    except Exception as exc:  # GCA 失败不挡其它数据：该场景自动跳过
        print(f"[WARN] build_hint_context: GCA 分析失败 meeting_id={meeting_id}: {exc}")
        gca_metrics = {}

    dimension_results = list(dimension_results or [])
    topic = getattr(meeting, "topic", None)
    discussion_topic = topic.strip() if isinstance(topic, str) else ""
    raw_stage = getattr(meeting, "stage", None)
    stage = raw_stage.strip() if isinstance(raw_stage, str) and raw_stage.strip() else "讨论中"
    return HintContext(
        meeting_id=str(meeting_id),
        meeting_status=str(meeting.status),
        now=float(now),
        discussion_topic=discussion_topic,
        stage=stage,
        online_students=online_member_ids(meeting_id, db),
        utterances=utterance_dicts,
        gca_metrics=gca_metrics,
        cognitive_results=_cognitive_results(dimension_results, utterance_dicts),
        dimension_results=dimension_results,
        hint_history=_hint_history(db, meeting_id, meeting),
    )
