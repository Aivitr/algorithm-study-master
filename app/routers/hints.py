"""Hint 发送记录、教师确认与学生响应。"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models import ActiveClassroomSession, HintLog, Meeting, Transcript, User
from app.services.hint_delivery import dispatch_hint, ignore_candidate
from app.services.hint_repository import expire_hints, get_hint_history
from app.services.session_service import SessionContext, require_session


def _expire_batch():
    from app.core.database import SessionLocal

    with SessionLocal() as db:
        expire_hints(db)


async def _sweep():
    while True:
        try:
            await asyncio.to_thread(_expire_batch)
        except Exception:
            logging.getLogger(__name__).exception("Hint expiry sweep failed")
        await asyncio.sleep(30)


@asynccontextmanager
async def _lifespan(app):
    if os.getenv("HINT_SCHEDULER_ENABLED", "1") != "1":
        yield
        return
    task = asyncio.create_task(_sweep())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


router = APIRouter(lifespan=_lifespan)


class HintSendRequest(BaseModel):
    teacher_edit: str | None = Field(default=None, min_length=1, max_length=2000)


class HintResponseRequest(BaseModel):
    response: Literal["acknowledged", "need_help", "dismissed"]


def _iso(value):
    return value.isoformat() if value else None


def _teacher_row(db: Session, ctx: SessionContext, hint_id: int) -> HintLog:
    row = db.query(HintLog).filter(HintLog.id == hint_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="提示不存在")
    meeting = db.query(Meeting).filter(Meeting.id == row.meeting_id).first()
    if meeting is None:
        raise HTTPException(status_code=404, detail="课堂不存在")
    if ctx.user.role != "teacher" or int(meeting.teacher_id) != int(ctx.user.id):
        raise HTTPException(status_code=403, detail="只有本课堂教师可以操作提示")
    return row


@router.post("/api/hint-logs/{hint_id}/send")
async def send_hint(
    hint_id: int,
    payload: HintSendRequest | None = None,
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    _teacher_row(db, ctx, hint_id)
    row = await dispatch_hint(
        db, hint_id, payload.teacher_edit if payload else None, teacher_id=int(ctx.user.id)
    )
    return {"status": "success", "hint_id": row.id, "sent_at": _iso(row.sent_at)}


@router.post("/api/hint-logs/{hint_id}/ignore")
def ignore_hint(
    hint_id: int,
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    _teacher_row(db, ctx, hint_id)
    ignore_candidate(db, hint_id, teacher_id=int(ctx.user.id))
    return {"status": "success", "hint_id": hint_id, "hint_status": "ignored"}


@router.post("/api/hint-logs/{hint_id}/response")
def respond_hint(
    hint_id: int,
    payload: HintResponseRequest,
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    row = db.query(HintLog).filter(HintLog.id == hint_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="提示不存在")
    if row.status != "sent":
        raise HTTPException(status_code=409, detail="提示尚未发送")
    if ctx.user.role != "student":
        raise HTTPException(status_code=403, detail="只有学生可以回应提示")

    if row.target_type == "student":
        if str(ctx.user.id) != str(row.target_user_id):
            raise HTTPException(status_code=403, detail="只能回应发给自己的提示")
    else:
        is_participant = (
            db.query(ActiveClassroomSession.id)
            .filter(
                ActiveClassroomSession.meeting_id == row.meeting_id,
                ActiveClassroomSession.user_id == ctx.user.id,
            )
            .first()
            is not None
            or db.query(Transcript.id)
            .filter(
                Transcript.meeting_id == row.meeting_id,
                Transcript.user_id == ctx.user.id,
            )
            .first()
            is not None
        )
        if not is_participant:
            raise HTTPException(status_code=403, detail="你尚未加入该课堂")

    row.response = payload.response  # type: ignore[assignment]
    db.commit()
    return {"status": "success", "hint_id": hint_id, "response": payload.response}


@router.get("/api/hint-logs/{meeting_id}")
def list_hint_logs(
    meeting_id: int,
    status: Literal["candidate", "sent", "ignored", "expired", "failed"] | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if meeting is None:
        raise HTTPException(status_code=404, detail="课堂不存在")
    if ctx.user.role != "teacher" or int(meeting.teacher_id) != int(ctx.user.id):
        raise HTTPException(status_code=403, detail="只有本课堂教师可以查看提示记录")

    rows = get_hint_history(db, meeting_id, limit, status)
    user_ids = {
        int(row.target_user_id)
        for row in rows
        if row.target_user_id and str(row.target_user_id).isdigit()
    }
    names = (
        {str(user.id): user.username for user in db.query(User).filter(User.id.in_(user_ids))}
        if user_ids
        else {}
    )
    return {
        "status": "success",
        "meeting_id": meeting_id,
        "logs": [
            {
                "id": row.id,
                "evidence_id": f"H#{row.id}",
                "dedupe_key": row.dedupe_key,
                "hint_type": row.hint_type,
                "target_type": row.target_type,
                "target_user_id": row.target_user_id,
                "target_name": names.get(str(row.target_user_id)),
                "trigger_reason": row.trigger_reason,
                "evidence": row.evidence or {},
                "evidence_ids": row.evidence_ids or [],
                "text": row.text,
                "model": row.model,
                "prompt_version": row.prompt_version,
                "status": row.status,
                "created_by": row.created_by,
                "sent_at": _iso(row.sent_at),
                "created_at": _iso(row.created_at),
                "response": row.response,
                "source": row.source,
                "original_text": row.original_text,
                "expires_at": _iso(row.expires_at),
                "handled_at": _iso(row.handled_at),
                "parent_hint_id": row.parent_hint_id,
                "round_number": row.round_number,
                "guidance_goal": row.guidance_goal,
                "expected_response": row.expected_response,
                "evaluation_status": row.evaluation_status,
                "evaluation_reason": row.evaluation_reason,
                "evaluated_at": _iso(row.evaluated_at),
            }
            for row in rows
        ],
    }
