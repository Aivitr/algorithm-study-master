"""Hint 发送记录。"""

from datetime import datetime, timedelta

from sqlalchemy import JSON, NVARCHAR, Column, DateTime, ForeignKey, Index, Integer
from sqlalchemy import text as sql_text

from app.models.base import Base

REVIEW_SECONDS = 120


def _deadline(context):
    values = context.get_current_parameters()
    if values.get("status") == "candidate":
        return (values.get("created_at") or datetime.now()) + timedelta(seconds=REVIEW_SECONDS)
    return None


class HintLog(Base):
    __tablename__ = "hint_logs"
    id = Column(Integer, primary_key=True, index=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id"), nullable=False)
    dedupe_key = Column(NVARCHAR(200), nullable=False)
    hint_type = Column(NVARCHAR(30), nullable=False)
    target_type = Column(NVARCHAR(20), nullable=False)
    target_user_id = Column(NVARCHAR(50))
    trigger_reason = Column(NVARCHAR(2000))
    evidence = Column(JSON, default=dict)
    evidence_ids = Column(JSON, default=list)
    text = Column(NVARCHAR(2000))
    model = Column(NVARCHAR(50))
    prompt_version = Column(NVARCHAR(30))
    status = Column(NVARCHAR(20), nullable=False, default="sent")
    source = Column(NVARCHAR(30))
    original_text = Column(NVARCHAR(2000))
    expires_at = Column(DateTime, default=_deadline)
    handled_at = Column(DateTime)
    parent_hint_id = Column(Integer, ForeignKey("hint_logs.id"))
    round_number = Column(Integer, nullable=False, default=1, server_default="1")
    guidance_goal = Column(NVARCHAR(2000))
    expected_response = Column(NVARCHAR(2000))
    evaluation_status = Column(NVARCHAR(30))
    evaluation_reason = Column(NVARCHAR(2000))
    evaluated_at = Column(DateTime)
    created_by = Column(Integer, ForeignKey("users.id"))
    sent_at = Column(DateTime)
    response = Column(NVARCHAR(2000))
    created_at = Column(DateTime, default=datetime.now)


Index("idx_hint_logs_meeting_created", HintLog.meeting_id, HintLog.created_at)

# 旧规则会在冷却结束后复用同一键，只约束新流程中尚未完成的任务。
_active = sql_text("source = 'multimodal' AND status IN ('generating','candidate','sending')")
Index(
    "uq_hint_active",
    HintLog.meeting_id,
    HintLog.dedupe_key,
    unique=True,
    sqlite_where=_active,
    mssql_where=_active,
)
_child = sql_text("parent_hint_id IS NOT NULL")
Index(
    "uq_hint_parent", HintLog.parent_hint_id, unique=True, sqlite_where=_child, mssql_where=_child
)
