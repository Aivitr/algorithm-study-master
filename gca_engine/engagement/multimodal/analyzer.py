"""Normalize dimension outcomes at the shared protocol boundary."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from .client import ModelError
from .cognitive import CognitiveNoEvidence
from .protocols import MultimodalResult

DimensionCall = Callable[[], Any]


def _is_no_input_error(exc: BaseException) -> bool:
    """Detect a dimension module's no-input signal without importing it.

    认知模块没有可用文本时抛 ``CognitiveNoInput``，其余失败抛
    ``CognitiveModelError``；两者都是 ValueError 子类，通过类名沿 MRO
    识别，避免编排入口依赖尚未合入的具体模块。
    """
    return any(cls.__name__.endswith("NoInput") for cls in type(exc).__mro__)


def _as_dict(result: Any) -> dict[str, Any] | None:
    """Accept dict envelopes and dataclass-like results (e.g. MultimodalResult)."""
    if isinstance(result, dict):
        return result
    if hasattr(result, "to_dict") and callable(result.to_dict):
        converted = result.to_dict()
        if isinstance(converted, dict):
            return converted
    return None


def _same_instant(returned: object, expected: str) -> bool:
    """Compare envelope timestamps as instants, tolerating format differences.

    各维度模块可能截断到秒、使用 ``Z`` 或偏移量写法；解析后相差不足一秒
    视为同一分析时刻，超过一秒视为时间错位。无法解析的返回值按不一致处理。
    """
    if returned == expected:
        return True
    try:
        if isinstance(returned, str):
            delta = datetime.fromisoformat(returned) - datetime.fromisoformat(expected)
            return abs(delta.total_seconds()) < 1.0
    except (TypeError, ValueError):
        pass
    return False


def analyze_multimodal(
    *,
    meeting_id: str,
    student_id: str,
    timestamp: datetime,
    behavioral: DimensionCall | None,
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
        fallback_status = "error" if analyze else "no_input"
        fallback = {
            "dimension": name,
            "student_id": student_id,
            "timestamp": timestamp_text,
            "status": fallback_status,
            "analysis": {},
            "evidence": [],
        }
        try:
            result = _as_dict(analyze()) if analyze else fallback
            if (
                not isinstance(result, dict)
                or result.get("dimension") != name
                or result.get("student_id") != student_id
                or not _same_instant(result.get("timestamp"), timestamp_text)
                or result.get("status") not in ("success", "no_input", "error")
                or not isinstance(result.get("analysis"), dict)
                or not isinstance(result.get("evidence"), list)
            ):
                result = fallback
            elif result["status"] != "success":
                result = {**fallback, "status": result["status"]}
            else:
                result = MultimodalResult.from_dict(result).to_dict()
        except CognitiveNoEvidence:
            result = fallback
            if name == "cognitive":
                result = {
                    **fallback,
                    "status": "success",
                    "analysis": {"cognitive_types": [], "description": "无充分认知证据"},
                }
        except (ModelError, TimeoutError, ConnectionError):
            result = fallback
        except (ValueError, TypeError) as exc:
            if _is_no_input_error(exc):
                result = {**fallback, "status": "no_input"}
            else:
                result = fallback
        dimensions[name] = result

    return {
        "meeting_id": meeting_id,
        "student_id": student_id,
        "timestamp": timestamp_text,
        "dimensions": dimensions,
    }
