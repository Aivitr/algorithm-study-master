"""Coordinate three dimension callables while the shared protocol is finalized."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from .client import ModelError

DimensionCall = Callable[[], dict[str, Any]]


def analyze_multimodal(
    *,
    meeting_id: str,
    student_id: str,
    timestamp: datetime,
    behavioral: DimensionCall,
    emotional: DimensionCall | None = None,
    cognitive: DimensionCall | None = None,
) -> dict[str, Any]:
    if not meeting_id.strip() or not student_id.strip() or timestamp.utcoffset() is None:
        raise ValueError("meeting_id, student_id and timezone-aware timestamp are required")
    timestamp_text = timestamp.isoformat()
    dimensions = {}
    for name, analyze in (
        ("emotional", emotional),
        ("behavioral", behavioral),
        ("cognitive", cognitive),
    ):
        fallback = {
            "dimension": name,
            "student_id": student_id,
            "timestamp": timestamp_text,
            "status": "error" if analyze else "no_input",
            "analysis": {},
            "evidence": [],
        }
        try:
            result = analyze() if analyze else fallback
            if (
                not isinstance(result, dict)
                or result.get("dimension") != name
                or result.get("student_id") != student_id
                or result.get("timestamp") != timestamp_text
                or result.get("status") not in ("success", "no_input", "error")
                or not isinstance(result.get("analysis"), dict)
                or not isinstance(result.get("evidence"), list)
            ):
                result = fallback
        except ModelError:
            result = fallback
        dimensions[name] = result

    return {
        "meeting_id": meeting_id,
        "student_id": student_id,
        "timestamp": timestamp_text,
        "dimensions": dimensions,
    }
