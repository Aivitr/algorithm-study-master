# -*- coding: utf-8 -*-
"""三维投入（多模态）统一分析服务。

按「最近 N 秒」窗口选取真实课堂素材，交给 gca_engine 已有的三个维度分析函数，
再经 analyze_multimodal() 统一汇总：

    情感 / 行为 ← 窗口内该学生的摄像头快照（没有快照时退回视频片段抽帧）
    认知       ← 窗口内的课堂发言（build_utterances 的 Utterance）

本模块只负责「选素材 + 调模型 + 拼结果」，不修改 gca_engine 的任何实现。
某个维度失败（缺素材、模型未配置、模型报错）不影响其他维度。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.paths import PROJECT_ROOT
from app.models import EmotionLog, Meeting, Transcript, User
from app.services.engagement_service import build_utterances
from gca_engine.engagement.multimodal.analyzer import analyze_multimodal
from gca_engine.engagement.multimodal.behavioral import Frame, analyze_behavioral
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig
from gca_engine.engagement.multimodal.cognitive import analyze_cognitive
from gca_engine.engagement.multimodal.emotional import analyze_emotional_multimodal
from gca_engine.engagement.multimodal.prompts.emotional import EMOTION_LABELS_ZH
from gca_engine.schemas import Utterance

DEFAULT_WINDOW_SECONDS = 60
MAX_WINDOW_SECONDS = 600
MAX_FRAMES = 5
MAX_CLASS_STUDENTS = 4

DIMENSIONS = ("behavioral", "emotional", "cognitive")

BEHAVIOR_ITEMS = (
    ("participation_behavior", "参与行为"),
    ("communication_behavior", "交流行为"),
    ("listening_behavior", "倾听行为"),
    ("operation_behavior", "操作行为"),
    ("behavior_changes", "行为变化"),
)


# --------------------------------------------------------------------------- 模型配置
def _model_base_url() -> str:
    return (os.getenv("GCA_MODEL_BASE_URL") or settings.llm.base_url or "").rstrip("/")


def _api_key_env_name() -> str:
    """优先 GCA_MODEL_API_KEY；否则把现有 LLM Key 借过来（仅补齐空值）。"""
    if not os.getenv("GCA_MODEL_API_KEY"):
        fallback = os.getenv("LLM_API_KEY") or getattr(settings.llm, "api_key", "")
        if fallback:
            os.environ["GCA_MODEL_API_KEY"] = fallback
    return "GCA_MODEL_API_KEY"


def _model_name(dimension: str) -> str:
    default = "qwen3.8-flash" if dimension == "cognitive" else "qwen3.8-omni-flash"
    return os.getenv(f"GCA_{dimension.upper()}_MODEL", default)


def _client(dimension: str) -> ModelClient:
    config = ModelConfig(
        model=_model_name(dimension),
        base_url=_model_base_url(),
        api_key_env=_api_key_env_name(),
        max_images=MAX_FRAMES,
        timeout=60.0,
        max_retries=0,
    )
    return ModelClient(config)


# --------------------------------------------------------------------------- 时间窗口
def resolve_window(meeting: Meeting, window_seconds: int) -> tuple[datetime, datetime]:
    end = meeting.ended_at or datetime.now()
    seconds = max(10, min(int(window_seconds or DEFAULT_WINDOW_SECONDS), MAX_WINDOW_SECONDS))
    return end - timedelta(seconds=seconds), end


# --------------------------------------------------------------------------- 画面素材
def _read_image_bytes(path_or_url: str) -> bytes | None:
    text = str(path_or_url or "").strip().replace("\\", "/")
    if not text:
        return None
    if text.startswith(("http://", "https://")):
        try:
            import requests

            response = requests.get(text, timeout=10)
            return response.content if response.ok else None
        except Exception:
            return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = Path(PROJECT_ROOT) / text.lstrip("/")
    try:
        return candidate.read_bytes() if candidate.is_file() else None
    except OSError:
        return None


def _video_frames(video_url: str, base_time: datetime, limit: int = 3) -> list[Frame]:
    """快照缺失时，用已有视频片段抽几帧（复用 cv2 抽帧思路）。"""
    try:
        import cv2
    except ImportError:
        return []
    text = str(video_url or "").strip().replace("\\", "/")
    if not text:
        return []
    path: str | None = None
    temp_file: str | None = None
    if text.startswith(("http://", "https://")):
        data = _read_image_bytes(text)
        if not data:
            return []
        import tempfile

        handle = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        handle.write(data)
        handle.close()
        temp_file = path = handle.name
    else:
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = Path(PROJECT_ROOT) / text.lstrip("/")
        if not candidate.is_file():
            return []
        path = str(candidate)

    frames: list[Frame] = []
    capture = None
    try:
        capture = cv2.VideoCapture(path)
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        if total > 0:
            picks = [max(0, min(total - 1, int(total * ratio))) for ratio in (0.15, 0.5, 0.85)]
            for index in picks[:limit]:
                capture.set(cv2.CAP_PROP_POS_FRAMES, index)
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                ok, encoded = cv2.imencode(".jpg", frame)
                if not ok:
                    continue
                offset = index / fps if fps > 0 else 0.0
                stamp = (base_time + timedelta(seconds=offset)).isoformat()
                frames.append(Frame(content=encoded.tobytes(), timestamp=stamp))
    except Exception:
        frames = []
    finally:
        if capture is not None:
            capture.release()
        if temp_file:
            try:
                os.remove(temp_file)
            except OSError:
                pass
    return frames


def collect_frames(
    db: Session, meeting_id: int, user_id: int, start: datetime, end: datetime
) -> list[Frame]:
    """窗口内的摄像头画面：优先快照，缺失时退回视频抽帧。"""
    rows = (
        db.query(EmotionLog)
        .filter(
            EmotionLog.meeting_id == meeting_id,
            EmotionLog.user_id == user_id,
            EmotionLog.created_at >= start,
            EmotionLog.created_at <= end,
            EmotionLog.snapshot_path.isnot(None),
        )
        .order_by(EmotionLog.created_at.asc())
        .all()
    )
    frames: list[Frame] = []
    for row in rows:
        content = _read_image_bytes(row.snapshot_path or "")
        if not content:
            continue
        stamp = (row.created_at or datetime.now()).isoformat()
        frames.append(Frame(content=content, timestamp=stamp))
    if frames:
        if len(frames) > MAX_FRAMES:
            step = len(frames) / MAX_FRAMES
            frames = [frames[int(i * step)] for i in range(MAX_FRAMES)]
        return frames

    videos = (
        db.query(EmotionLog)
        .filter(
            EmotionLog.meeting_id == meeting_id,
            EmotionLog.user_id == user_id,
            EmotionLog.created_at >= start,
            EmotionLog.created_at <= end,
            EmotionLog.video_url.isnot(None),
        )
        .order_by(EmotionLog.created_at.asc())
        .all()
    )
    for row in videos[:1]:
        frames = _video_frames(row.video_url or "", row.created_at or start)
        if frames:
            break
    return frames


# --------------------------------------------------------------------------- 发言素材
def _meeting_origin(meeting: Meeting, transcripts: list[Transcript]) -> datetime:
    if meeting.started_at is not None:
        return meeting.started_at
    times = [row.created_at or row.timestamp for row in transcripts]
    times = [value for value in times if value is not None]
    return min(times) if times else (meeting.created_at or datetime.now())


def collect_utterances(
    db: Session, meeting: Meeting, start: datetime, end: datetime
) -> tuple[list[Utterance], dict[str, str], dict[str, str]]:
    """窗口内的发言：复用 build_utterances()，再按时间窗过滤并补原文/归属。"""
    _, utterances = build_utterances(meeting.id, db)
    if not utterances:
        return [], {}, {}

    transcript_rows = (
        db.query(Transcript)
        .filter(Transcript.meeting_id == meeting.id)
        .order_by(Transcript.id.asc())
        .all()
    )
    student_rows = [
        row
        for row in transcript_rows
        if getattr(getattr(row, "user", None), "role", None) != "teacher"
    ]
    origin = _meeting_origin(meeting, student_rows)
    window_start = max(0.0, (start - origin).total_seconds())
    window_end = max(0.0, (end - origin).total_seconds())

    by_id = {str(row.id): row for row in student_rows}
    selected: list[Utterance] = []
    original_text: dict[str, str] = {}
    speaker: dict[str, str] = {}
    for utterance in utterances:
        if not (window_start <= float(utterance.timestamp) <= window_end):
            continue
        row = by_id.get(str(utterance.utterance_id))
        if row is None:
            continue
        selected.append(utterance)
        original_text[str(utterance.utterance_id)] = row.content or ""
        speaker[str(utterance.utterance_id)] = str(row.user_id)
    return selected, original_text, speaker


# --------------------------------------------------------------------------- 旧统计
def _speech_stats(
    db: Session, meeting_id: int, user_id: int | None, start: datetime, end: datetime
) -> dict[str, Any]:
    rows = (
        db.query(Transcript)
        .filter(
            Transcript.meeting_id == meeting_id,
            Transcript.created_at >= start,
            Transcript.created_at <= end,
        )
        .all()
    )
    rows = [row for row in rows if getattr(getattr(row, "user", None), "role", None) != "teacher"]
    total = len(rows)
    if user_id is None:
        speakers = {row.user_id for row in rows}
        return {
            "speech_count": total,
            "speech_total": total,
            "speaker_count": len(speakers),
            "speech_ratio": 1.0 if total else 0.0,
            "avg_relevance": _mean_relevance(rows),
        }
    mine = [row for row in rows if int(row.user_id) == int(user_id)]
    count = len(mine)
    return {
        "speech_count": count,
        "speech_total": total,
        "speaker_count": len({row.user_id for row in rows}),
        "speech_ratio": round(count / total, 4) if total else 0.0,
        "avg_relevance": _mean_relevance(mine),
    }


def _mean_relevance(rows: list[Transcript]) -> float | None:
    values = [
        float(row.relevance_score)
        for row in rows
        if row.relevance_score is not None and 0 <= float(row.relevance_score) <= 100
    ]
    return round(sum(values) / len(values), 1) if values else None


# --------------------------------------------------------------------------- 维度摘要
def _behavior_summary(analysis: dict[str, Any]) -> str:
    parts = []
    for key, label in BEHAVIOR_ITEMS:
        value = analysis.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{label}：{value.strip()}")
    return "；".join(parts)


def _present(dimension: str, result: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
    """把 gca 结果整理成前端直接可渲染的结构（指标 + 概括）。"""
    analysis = result.get("analysis") or {}
    status = result.get("status") or "error"
    metrics: list[dict[str, str]] = []
    summary = ""

    if dimension == "behavioral":
        summary = _behavior_summary(analysis) if status == "success" else ""
        metrics.append({"label": "发言次数", "value": str(stats.get("speech_count", 0))})
        metrics.append(
            {
                "label": "发言占比",
                "value": f"{round(float(stats.get('speech_ratio') or 0) * 100, 1)}%",
            }
        )
    elif dimension == "emotional":
        if status == "success":
            label = str(analysis.get("emotion_label") or "")
            metrics.append(
                {"label": "情绪标签", "value": EMOTION_LABELS_ZH.get(label, label or "—")}
            )
            summary = str(analysis.get("description") or "")
        else:
            metrics.append({"label": "情绪标签", "value": "—"})
    else:  # cognitive
        relevance = stats.get("avg_relevance")
        metrics.append(
            {"label": "平均相关度", "value": "—" if relevance is None else f"{relevance:.1f}"}
        )
        if status == "success":
            summary = str(analysis.get("description") or "")

    return {
        "status": status,
        "summary": summary,
        "metrics": metrics,
        "analysis": analysis,
        "evidence": result.get("evidence") or [],
    }


# --------------------------------------------------------------------------- 单人分析
def analyze_student(
    db: Session,
    meeting: Meeting,
    user: User,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
) -> dict[str, Any]:
    start, end = resolve_window(meeting, window_seconds)
    frames = collect_frames(db, int(meeting.id), int(user.id), start, end)
    utterances, original_text, speaker = collect_utterances(db, meeting, start, end)
    stats = _speech_stats(db, int(meeting.id), int(user.id), start, end)
    context_text = str(meeting.topic or "")
    student_key = str(user.id)
    # 讨论上下文：课堂主题 + 窗口内其他同学最近三条发言（只作场景说明，不作证据）
    others = [
        f"同学{utterance.speaker_id}：{original_text.get(str(utterance.utterance_id), '')[:60]}"
        for utterance in utterances
        if str(utterance.speaker_id) != student_key
    ][-3:]
    if others:
        context_text = context_text + "\n最近讨论：\n" + "\n".join(others)
    now = datetime.now(timezone.utc)

    def emotional():
        return analyze_emotional_multimodal(
            student_key,
            [frame.content for frame in frames],
            client=_client("emotional"),
            timestamp=now,
            discussion_context=context_text,
        )

    def behavioral():
        return analyze_behavioral(
            _client("behavioral"),
            student_id=student_key,
            timestamp=now,
            frames=frames,
            context=context_text,
        )

    def cognitive():
        return analyze_cognitive(
            meeting_id=str(meeting.id),
            student_id=student_key,
            timestamp=now.isoformat(),
            utterances=utterances,
            original_text_by_id=original_text,
            verified_speaker_by_id=speaker,
            client=_client("cognitive"),
            discussion_topic=str(meeting.topic or ""),
            discussion_context=context_text,
        )

    result = analyze_multimodal(
        meeting_id=str(meeting.id),
        student_id=student_key,
        timestamp=now,
        emotional=emotional if frames else None,
        behavioral=behavioral if frames else None,
        cognitive=cognitive if utterances else None,
    )
    dims = {name: _present(name, result["dimensions"][name], stats) for name in DIMENSIONS}
    return {
        "scope": "student",
        "meeting_id": int(meeting.id),
        "window": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "seconds": int(round((end - start).total_seconds())),
        },
        "generated_at": now.isoformat(),
        "target": {"user_id": int(user.id), "username": user.username},
        "stats": stats,
        "inputs": {"frames": len(frames), "utterances": len(utterances)},
        "dimensions": dims,
        # 个人三维投入概括（前端「简单概括」直接取这里）
        "summaries": {name: dims[name]["summary"] for name in DIMENSIONS},
    }


# --------------------------------------------------------------------------- 全班汇总
def _class_students(db: Session, meeting_id: int, start: datetime, end: datetime) -> list[User]:
    ids: set[int] = set()
    for row in db.query(Transcript.user_id).filter(
        Transcript.meeting_id == meeting_id,
        Transcript.created_at >= start,
        Transcript.created_at <= end,
    ):
        ids.add(int(row[0]))
    for row in db.query(EmotionLog.user_id).filter(
        EmotionLog.meeting_id == meeting_id,
        EmotionLog.created_at >= start,
        EmotionLog.created_at <= end,
    ):
        ids.add(int(row[0]))
    if not ids:
        for row in db.query(Transcript.user_id).filter(Transcript.meeting_id == meeting_id):
            ids.add(int(row[0]))
    users = db.query(User).filter(User.id.in_(ids)).all() if ids else []
    return [user for user in users if getattr(user, "role", None) != "teacher"]


def _unique_join(values: Any) -> str:
    """拼接描述，去掉重复句子（多个学生可能得到同一句概括）。"""
    seen: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.append(text)
    return "；".join(seen)


def _aggregate(
    dimension: str, results: list[dict[str, Any]], stats: dict[str, Any]
) -> dict[str, Any]:
    """把若干学生的同一维度合并成一个班级视图。"""
    items = [item["dimensions"][dimension] for item in results]
    successes = [item for item in items if item.get("status") == "success"]
    if successes:
        status = "success"
    elif any(item.get("status") == "error" for item in items):
        status = "error"
    else:
        status = "no_input"

    metrics: list[dict[str, str]] = []
    analysis: dict[str, Any] = {}
    summary = ""
    if dimension == "behavioral":
        metrics = [
            {"label": "发言总次数", "value": str(stats.get("speech_count", 0))},
            {"label": "参与人数", "value": str(stats.get("speaker_count", 0))},
        ]
        summary = "；".join(
            f"{item['target']['username']}：{item['dimensions'][dimension]['summary']}"
            for item in results
            if item["dimensions"][dimension]["status"] == "success"
            and item["dimensions"][dimension].get("summary")
        )[:400]
    elif dimension == "emotional":
        counts: dict[str, int] = {}
        for success in successes:
            label = str(success.get("analysis", {}).get("emotion_label") or "")
            if label:
                counts[label] = counts.get(label, 0) + 1
        dominant = max(counts, key=counts.__getitem__) if counts else ""
        metrics = [{"label": "主导情绪", "value": EMOTION_LABELS_ZH.get(dominant, dominant or "—")}]
        summary = _unique_join(success.get("summary", "") for success in successes)[:400]
        analysis = {"emotion_distribution": counts}
    else:
        metrics = [
            {
                "label": "平均相关度",
                "value": "—"
                if stats.get("avg_relevance") is None
                else f"{stats['avg_relevance']:.1f}",
            }
        ]
        summary = _unique_join(success.get("summary", "") for success in successes)[:400]

    return {
        "status": status,
        "summary": summary,
        "metrics": metrics,
        "analysis": analysis,
        "evidence": [ev for success in successes for ev in (success.get("evidence") or [])][:20],
    }


def student_options(
    db: Session, meeting: Meeting, window_seconds: int = DEFAULT_WINDOW_SECONDS
) -> list[dict[str, Any]]:
    """教师端「范围」下拉可选项。"""
    start, end = resolve_window(meeting, window_seconds)
    users = _class_students(db, int(meeting.id), start, end)
    return [{"user_id": int(user.id), "username": user.username} for user in users]


def analyze_class(
    db: Session,
    meeting: Meeting,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
) -> dict[str, Any]:
    start, end = resolve_window(meeting, window_seconds)
    students = _class_students(db, int(meeting.id), start, end)[:MAX_CLASS_STUDENTS]
    results = [analyze_student(db, meeting, user, window_seconds) for user in students]
    stats = _speech_stats(db, int(meeting.id), None, start, end)
    dims = {name: _aggregate(name, results, stats) for name in DIMENSIONS}
    return {
        "scope": "class",
        "meeting_id": int(meeting.id),
        "window": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "seconds": int(round((end - start).total_seconds())),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target": None,
        "stats": stats,
        "inputs": {
            "students": len(results),
            "frames": sum(item["inputs"]["frames"] for item in results),
            "utterances": sum(item["inputs"]["utterances"] for item in results),
        },
        "students": [
            {"user_id": item["target"]["user_id"], "username": item["target"]["username"]}
            for item in results
        ],
        "analyzed": len(results),
        "dimensions": dims,
        "summaries": {name: dims[name]["summary"] for name in DIMENSIONS},
    }
