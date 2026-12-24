"""三维学习投入读取。

写入由后续整合层负责；这里只提供按课堂、维度、学生过滤的只读查询。
学生只能看自己的曲线，小组级曲线只对教师返回。
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models import Meeting, User
from app.models.engagement import EngagementCurve
from app.services.session_service import SessionContext, require_session
from app.services.user_lookup import resolve_user_by_identifier

router = APIRouter()

DIMENSIONS = ("emotional", "behavioral", "cognitive")

# 三维投入多模态分析时间窗（秒）的默认值与上限，与前端滑块/接口参数保持一致
DEFAULT_WINDOW_SECONDS = 60
MAX_WINDOW_SECONDS = 600


@router.get("/api/engagement/{meeting_id}")
async def get_engagement(
    meeting_id: int,
    dimension: str | None = None,
    user_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if meeting is None:
        raise HTTPException(status_code=404, detail="课堂不存在")

    if dimension is not None and dimension not in DIMENSIONS:
        raise HTTPException(status_code=422, detail="dimension 必须是三个维度之一")

    is_teacher = ctx.user.role == "teacher"
    if is_teacher:
        if int(meeting.teacher_id) != int(ctx.user.id):
            raise HTTPException(status_code=403, detail="只能查看自己课堂的投入数据")
    else:
        if user_id is not None and int(user_id) != int(ctx.user.id):
            raise HTTPException(status_code=403, detail="只能查看自己的投入数据")
        user_id = int(ctx.user.id)

    query = db.query(EngagementCurve).filter(EngagementCurve.meeting_id == meeting_id)
    if dimension is not None:
        query = query.filter(EngagementCurve.dimension == dimension)
    if user_id is not None:
        query = query.filter(EngagementCurve.user_id == user_id)

    rows = (
        query.order_by(
            EngagementCurve.window_start_second,
            EngagementCurve.dimension,
            EngagementCurve.user_id,
        )
        .limit(limit)
        .all()
    )

    return {
        "meeting_id": meeting_id,
        "status": "success",
        "curves": [
            {
                "id": row.id,
                "user_id": row.user_id,
                "dimension": row.dimension,
                "window_start_second": row.window_start_second,
                "window_end_second": row.window_end_second,
                "metrics": row.metrics or {},
                "status": row.status,
                "protocol_version": row.protocol_version,
            }
            for row in rows
        ],
    }


@router.get("/api/engagement/{meeting_id}/multimodal")
async def get_engagement_multimodal(
    meeting_id: int,
    window_seconds: int = Query(DEFAULT_WINDOW_SECONDS, ge=10, le=MAX_WINDOW_SECONDS),
    username: str | None = Query(None, description="教师指定要查看的学生（学号或姓名）"),
    scope: str = Query("student", pattern="^(student|class)$"),
    db: Session = Depends(get_db),
    ctx: SessionContext = Depends(require_session),
):
    """三维投入（多模态）统一分析。

    - 教师：scope=student + username 查看任一学生；scope=class 查看全班汇总
    - 学生：只能看自己（忽略 username/scope，强制个人）
    - 某一维度缺素材或模型失败时，其他维度照常返回
    """
    from app.services import multimodal_engagement_service as mes

    meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if meeting is None:
        raise HTTPException(status_code=404, detail="课堂不存在")

    is_teacher = ctx.user.role == "teacher"
    if is_teacher:
        if int(meeting.teacher_id) != int(ctx.user.id):
            raise HTTPException(status_code=403, detail="只能查看自己课堂的投入数据")
    else:
        username = None
        scope = "student"

    if is_teacher and scope == "class":
        return mes.analyze_class(db, meeting, window_seconds)

    user: User | None
    if is_teacher and username:
        user = resolve_user_by_identifier(db, username)
        if user is None or getattr(user, "role", None) == "teacher":
            raise HTTPException(status_code=404, detail="该学生不在本课堂")
    else:
        user = db.query(User).filter(User.id == int(ctx.user.id)).first()
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")

    payload = mes.analyze_student(db, meeting, user, window_seconds)
    if is_teacher:
        payload["students"] = mes.student_options(db, meeting, window_seconds)
    return payload
