"""Teacher actions. Claim the row before invoking the WebSocket transport."""

from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import and_, or_

from app.models import HintLog, User
from app.models.hint import REVIEW_SECONDS
from app.realtime.registry import manager
from app.services.hint_candidate_service import SEND_RATE_LIMIT, count_sent_recent
from app.services.hint_repository import expire_hints, lock_meeting


def _claim(db, hint_id, teacher_id, *, send, edit=None):
    row = db.get(HintLog, hint_id)
    if row is None:
        raise HTTPException(404, "提示不存在")
    mid = row.meeting_id
    meeting = lock_meeting(db, mid)
    if not meeting or meeting.teacher_id != teacher_id:
        raise HTTPException(403, "只有本课堂教师可以处理提示")
    now = datetime.now()
    if (
        row.status != "candidate"
        or (row.expires_at or row.created_at + timedelta(seconds=REVIEW_SECONDS)) <= now
    ):
        expire_hints(db, now, meeting_id=mid)
        raise HTTPException(409, "提示已处理或过期")
    values = {
        "status": "sending" if send else "ignored",
        "handled_at": now,
        "created_by": teacher_id,
    }
    username = None
    if send:
        if meeting.status != "running":
            raise HTTPException(409, "课堂未进行")
        if row.target_type == "student":
            uid = str(row.target_user_id)
            if not uid.isdecimal():
                raise HTTPException(409, "目标学生无效")
            username = db.query(User.username).filter_by(id=int(uid), role="student").scalar()
            if not username:
                raise HTTPException(409, "目标学生无效")
        elif row.target_type != "group" or row.target_user_id is not None:
            raise HTTPException(409, "提示目标不明确")
        if edit is not None:
            values.update(original_text=row.original_text or row.text, text=edit.strip())
        if not (values.get("text", row.text) or "").strip():
            raise HTTPException(422, "提示内容不能为空")
        sending = db.query(HintLog.id).filter_by(meeting_id=mid, status="sending").count()
        if count_sent_recent(db, mid) + sending >= SEND_RATE_LIMIT:
            raise HTTPException(429, "10 分钟内提示条数已达上限")
    now = datetime.now()
    changed = (
        db.query(HintLog)
        .filter_by(id=hint_id, status="candidate")
        .filter(
            or_(
                HintLog.expires_at > now,
                and_(
                    HintLog.expires_at.is_(None),
                    HintLog.created_at > now - timedelta(seconds=REVIEW_SECONDS),
                ),
            )
        )
        .update(values, synchronize_session=False)
    )
    db.commit()
    if not changed:
        raise HTTPException(409, "提示已处理或过期")
    db.refresh(row)
    return row, username


def ignore_candidate(db, hint_id, *, teacher_id):
    _claim(db, hint_id, teacher_id, send=False)


async def dispatch_hint(db, hint_id, teacher_edit=None, *, teacher_id):
    row, username = _claim(db, hint_id, teacher_id, send=True, edit=teacher_edit)
    payload = {
        "type": "topic_suggestion",
        "target": "personal" if username else "all",
        "hint_id": hint_id,
        "suggestion": row.text,
        "reason": "group_silence" if row.hint_type == "discussion_stall" else row.hint_type,
    }
    # Never forward the teacher's evidence, scores or evaluation to students.
    try:
        if username:
            await manager.send_to_user(row.meeting_id, username, payload)
        else:
            await manager.broadcast_to_meeting(row.meeting_id, payload)
    except Exception as exc:
        row.status = "failed"
        db.commit()
        raise HTTPException(502, "提示下发失败") from exc
    row.status = "sent"
    row.sent_at = datetime.now()
    db.commit()
    return row
