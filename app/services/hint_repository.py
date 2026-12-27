"""Hint persistence. Use a dedicated Session: mutating operations commit their work."""

from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from app.models import AnalysisRun, HintLog, Meeting
from app.models.hint import REVIEW_SECONDS
from app.services.hint_candidate_service import MAX_PENDING_HINTS, recent_hint_exists
from gca_engine.engagement.multimodal.protocols import HintOutput


def _fields(value):
    return asdict(value) if is_dataclass(value) else dict(value)


def get_meeting_state(db, meeting_id):
    return db.query(Meeting.status).filter_by(id=meeting_id).scalar()


def get_hint_history(db, meeting_id, limit=50, status=None):
    expire_hints(db, meeting_id=meeting_id)
    query = (
        db.query(HintLog)
        .filter_by(meeting_id=meeting_id)
        .filter(HintLog.status.notin_(("generating", "sending")))
    )
    if status:
        query = query.filter_by(status=status)
    return query.order_by(HintLog.id.desc()).limit(limit).all()


def save_cognitive(db, meeting_id, student_id, result):
    data = _fields(result)
    if (
        str(data["student_id"]) != str(student_id)
        or data["dimension"] != "cognitive"
        or str(data.get("meeting_id", meeting_id)) != str(meeting_id)
    ):
        raise ValueError("认知结果与课堂或学生不符")
    row = AnalysisRun(
        meeting_id=meeting_id,
        kind="hint_cognitive",
        source=str(student_id),
        status=data["status"],
        result=data,
    )
    db.add(row)
    db.commit()
    return row.id


def get_cognitive(db, meeting_id, student_id):
    rows = (
        db.query(AnalysisRun)
        .filter_by(meeting_id=meeting_id, kind="hint_cognitive", source=str(student_id))
        .order_by(AnalysisRun.id)
    )
    return [row.result for row in rows]


def get_or_windows(db, meeting_id):
    from app.services.gca_service import analyze_meeting_metrics

    result = analyze_meeting_metrics(meeting_id, db)
    return (result.get("timeline") or {}).get("sliding_5min", [])[-2:]


def expire_hints(db, now=None, *, meeting_id=None):
    now = now or datetime.now()
    query = db.query(HintLog).filter_by(status="candidate")
    if meeting_id is not None:
        query = query.filter_by(meeting_id=meeting_id)
    count = query.filter(
        or_(
            HintLog.expires_at <= now,
            HintLog.expires_at.is_(None)
            & (HintLog.created_at <= now - timedelta(seconds=REVIEW_SECONDS)),
        )
    ).update({"status": "expired", "handled_at": now}, synchronize_session=False)
    db.commit()
    return count


def lock_meeting(db, meeting_id):
    # Serialize admission and send quotas per classroom on SQL Server.
    return (
        db.query(Meeting)
        .with_hint(Meeting, "WITH (UPDLOCK, HOLDLOCK)", "mssql")
        .filter_by(id=meeting_id)
        .populate_existing()
        .first()
    )


def reserve_hint(db, candidate, *, guidance_goal=None, expected_response=None):
    """Return the reservation id, or None when another worker owns the task."""
    c = _fields(candidate)
    mid = int(c["meeting_id"])
    target = c["target_type"]
    uid = str(c["target_user_id"]) if c.get("target_user_id") is not None else None
    if target not in ("group", "student") or (target == "student") != bool(uid):
        raise ValueError("提示目标不合法")
    parent = c.get("parent_hint_id")
    number = c.get("round_number", 1)
    if number not in (1, 2) or (number == 2) != (parent is not None):
        raise ValueError("引导轮次不合法")
    expire_hints(db, meeting_id=mid)
    meeting = lock_meeting(db, mid)
    if not meeting or meeting.status != "running":
        db.rollback()
        return None
    if parent is not None:
        previous = (
            db.query(HintLog)
            .filter_by(
                id=parent,
                meeting_id=mid,
                round_number=1,
                target_type="student",
                target_user_id=uid,
                hint_type="cognitive_deepening",
                status="sent",
            )
            .first()
        )
        if (
            not previous
            or previous.evaluation_status not in ("partial", "unresolved")
            or c["hint_type"] != previous.hint_type
        ):
            db.rollback()
            raise ValueError("第二轮缺少有效的首轮记录")
    active = (
        db.query(HintLog.id)
        .filter_by(meeting_id=mid)
        .filter(HintLog.status.in_(("generating", "candidate", "sending")))
    )
    if (
        active.count() >= MAX_PENDING_HINTS
        or active.filter_by(dedupe_key=c["dedupe_key"]).first()
        or recent_hint_exists(db, mid, c["dedupe_key"], target)
    ):
        db.rollback()
        return None
    row = HintLog(
        meeting_id=mid,
        source="multimodal",
        status="generating",
        target_type=target,
        target_user_id=uid,
        hint_type=c["hint_type"],
        dedupe_key=c["dedupe_key"],
        trigger_reason=c["trigger_reason"],
        evidence=c.get("evidence", {}),
        evidence_ids=c.get("evidence_ids", []),
        round_number=number,
        parent_hint_id=parent,
        guidance_goal=guidance_goal,
        expected_response=expected_response,
    )
    db.add(row)
    try:
        db.flush()
        key = row.id
        db.commit()
        return key
    except IntegrityError:
        db.rollback()
        if (
            db.query(HintLog.id)
            .filter_by(meeting_id=mid)
            .filter(
                or_(
                    HintLog.dedupe_key == c["dedupe_key"],
                    HintLog.parent_hint_id == parent if parent is not None else False,
                )
            )
            .first()
        ):
            return None
        raise


def complete_hint(db, candidate_key, hint_result):
    """Use the id returned by reserve_hint so late completions cannot overwrite a retry."""
    query = db.query(HintLog).filter_by(id=candidate_key, status="generating")
    row = query.first()
    if row is None:
        return False
    now = datetime.now()
    values = {"status": "failed", "handled_at": now}
    try:
        result = HintOutput.from_dict(_fields(hint_result))
    except (ValueError, TypeError, KeyError):
        result = None
    if (
        result
        and result.status == "generated"
        and result.target == row.target_type
        and get_meeting_state(db, row.meeting_id) == "running"
    ):
        values = {
            "status": "candidate",
            "text": result.hint_content,
            "original_text": result.hint_content,
            "expires_at": now + timedelta(seconds=REVIEW_SECONDS),
            "evidence": {**(row.evidence or {}), "generation": _fields(result)},
        }
    changed = query.update(values, synchronize_session=False)
    db.commit()
    return bool(changed and values["status"] == "candidate")


def save_evaluation(db, evaluation):
    data = _fields(evaluation)
    state = data["evaluation_status"]
    if state not in {"resolved", "partial", "unresolved", "insufficient", "not_required"}:
        raise ValueError("未知评估状态")
    query = db.query(HintLog).filter_by(
        id=data["hint_id"], round_number=data["round_number"], status="sent"
    )
    row = query.first()
    if not row:
        raise ValueError("找不到对应轮次的已发送提示")
    query.update(
        {
            "evaluation_status": state,
            "evaluation_reason": data["evaluation_reason"],
            "evaluated_at": datetime.now(),
            "evidence": {**(row.evidence or {}), "evaluation": data},
        },
        synchronize_session=False,
    )
    db.commit()
