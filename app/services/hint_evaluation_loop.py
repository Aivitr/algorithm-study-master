"""Hint 评估闭环：已发送的认知提示 → 评估 → 落库 → 二轮追问候选。

每 30 秒由 hint_scheduler 与 generate_pending_hints 一起驱动。本模块只评估、
不发送；模型路径仅在显式注入 client 时执行（未授权时规则路径仍可定 insufficient
终态，其余等待）。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import HintLog, Meeting
from app.services.hint_context_service import build_hint_context
from app.services.hint_evaluation import build_followup_candidate, evaluate_hint_effect
from app.services.hint_generator import generate_hint
from app.services.hint_repository import complete_hint, reserve_hint, save_evaluation
from gca_engine.engagement.multimodal.client import ModelError


def _relative_sent_at(sent_at, meeting: Meeting) -> float | None:
    """把墙钟 sent_at 换算成课堂相对秒，与 utterance.timestamp 同一零点。"""
    if sent_at is None or meeting.started_at is None:
        return None
    return (sent_at - meeting.started_at).total_seconds()


def _hint_dict(row: HintLog, meeting: Meeting) -> dict:
    """把 HintLog 行适配成 evaluate_hint_effect 需要的 hint 口径（字段转 str/int）。"""
    return {
        "id": row.id,
        "meeting_id": str(row.meeting_id),
        "hint_type": row.hint_type,
        "target_type": row.target_type,
        "target_user_id": str(row.target_user_id) if row.target_user_id is not None else None,
        "round_number": row.round_number,
        "parent_hint_id": row.parent_hint_id,
        "status": row.status,
        "sent_at": _relative_sent_at(row.sent_at, meeting),
        "text": row.text,
        "guidance_goal": row.guidance_goal,
        "expected_response": row.expected_response,
    }


def _generate_round2(db, followup, ctx, client) -> int | None:
    """为二轮候选走 reserve → generate → complete，返回占位 id 或 None。"""
    key = reserve_hint(db, followup)
    if key is None:
        return None
    try:
        out = generate_hint(followup, ctx, client=client)
    except ModelError:
        complete_hint(db, key, None)
        return None
    complete_hint(db, key, out)
    return key


def evaluate_sent_hints(
    db: Session, meeting_id: int, *, client=None, now: float | None = None
) -> list[dict]:
    """评估本课堂已发送、尚未评估的认知提示；partial/unresolved 时追加二轮候选。

    只处理 hint_type=cognitive_deepening 且 evaluation_status 为空的 sent 记录。
    返回本次落库的评估结果列表（调试用）。
    """
    meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if meeting is None or meeting.status != "running":
        return []

    later_ctx = build_hint_context(db, meeting_id, now)
    if later_ctx is None:
        return []

    rows = (
        db.query(HintLog)
        .filter(
            HintLog.meeting_id == meeting_id,
            HintLog.status == "sent",
            HintLog.hint_type == "cognitive_deepening",
            HintLog.evaluation_status.is_(None),
        )
        .all()
    )

    results: list[dict] = []
    for row in rows:
        hint = _hint_dict(row, meeting)
        if hint["sent_at"] is None:
            continue  # started_at 缺失，无法统一时间轴，跳过
        try:
            evaluation = evaluate_hint_effect(hint, later_ctx, client=client)
        except ValueError:
            continue  # 缺 client / 时间轴异常 / 输入不合法：跳过本轮
        if evaluation is None:
            continue  # 有效发言不足三条：等待下一轮
        save_evaluation(db, evaluation)

        if evaluation.evaluation_status in ("partial", "unresolved"):
            followup = build_followup_candidate(hint, evaluation, now_second=later_ctx.now)
            if followup is not None:
                # 重新取上下文：hint_history 需带上刚落库的 evaluation_status，
                # 二轮 _cognitive_context 才能找到首轮的 partial/unresolved 记录。
                round2_ctx = build_hint_context(db, meeting_id, later_ctx.now)
                if round2_ctx is not None:
                    _generate_round2(db, followup, round2_ctx, client)
        results.append(evaluation.to_dict())
    return results
