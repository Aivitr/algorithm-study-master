"""Analyze already extracted images without coupling to the application media pipeline."""

import base64
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from typing import Any

from PIL import Image

from .client import ModelClient, ModelError
from .prompts.behavioral import FIELDS, SYSTEM_PROMPT

OBSERVATION_FIELDS = FIELDS[:-1]


@dataclass(frozen=True)
class Frame:
    """An encoded image and its source timestamp, in chronological order."""

    content: bytes = field(repr=False)
    timestamp: str


def _image_url(frame: Frame) -> str:
    if not isinstance(frame.content, bytes) or not frame.timestamp.strip():
        raise ModelError("invalid_image")
    try:
        with Image.open(BytesIO(frame.content), formats=("JPEG", "PNG")) as image:
            if image.format not in ("JPEG", "PNG"):
                raise ModelError("invalid_image")
            mime_type = Image.MIME[image.format]
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ModelError("invalid_image") from None
    encoded = base64.b64encode(frame.content).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _validate_output(
    result: dict[str, Any], frames: Sequence[Frame]
) -> tuple[dict[str, str | None], list[dict[str, Any]]]:
    analysis, evidence = result.get("analysis"), result.get("evidence")
    if not isinstance(analysis, dict) or set(analysis) != set(FIELDS):
        raise ModelError("invalid_analysis")
    if any(
        value is not None and (not isinstance(value, str) or not value.strip())
        for value in analysis.values()
    ):
        raise ModelError("invalid_analysis")
    if not isinstance(evidence, list):
        raise ModelError("invalid_evidence")

    timestamps_by_type: dict[str, set[str]] = {}
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {
            "frame_index",
            "timestamp",
            "behavior_type",
            "description",
        }:
            raise ModelError("invalid_evidence")
        index = item["frame_index"]
        kind = item["behavior_type"]
        description = item["description"]
        if (
            type(index) is not int
            or not 1 <= index <= len(frames)
            or item["timestamp"] != frames[index - 1].timestamp
            or kind not in OBSERVATION_FIELDS
            or not isinstance(description, str)
            or not description.strip()
        ):
            raise ModelError("invalid_evidence")
        timestamps_by_type.setdefault(kind, set()).add(item["timestamp"])

    if any(
        analysis[key] is not None and key not in timestamps_by_type for key in OBSERVATION_FIELDS
    ):
        raise ModelError("missing_evidence")
    if analysis["behavior_changes"] is not None and not any(
        len(timestamps) >= 2 for timestamps in timestamps_by_type.values()
    ):
        raise ModelError("missing_temporal_evidence")
    return analysis, evidence


def analyze_behavioral(
    client: ModelClient,
    *,
    student_id: str,
    timestamp: datetime,
    frames: Sequence[Frame],
    context: str = "",
) -> dict[str, Any]:
    """Return the assignment's provisional envelope for one student's images."""
    result: dict[str, Any] = {
        "dimension": "behavioral",
        "student_id": student_id,
        "timestamp": timestamp.isoformat(),
        "status": "no_input",
        "analysis": dict.fromkeys(FIELDS),
        "evidence": [],
    }
    if not isinstance(student_id, str) or not student_id.strip() or timestamp.utcoffset() is None:
        return {**result, "status": "error"}
    if not frames:
        return result
    try:
        if len(frames) > client.config.max_images:
            raise ModelError("unsupported_images")
        images = [_image_url(frame) for frame in frames]
        request = json.dumps(
            {
                "context": context,
                "frames": [
                    {"frame_index": index, "timestamp": frame.timestamp}
                    for index, frame in enumerate(frames, start=1)
                ],
            },
            ensure_ascii=False,
        )
        output = client.complete_json(
            SYSTEM_PROMPT, request, images=images, required_fields=("analysis", "evidence")
        )
        analysis, evidence = _validate_output(output, frames)
    except ModelError:
        return {**result, "status": "error"}
    return {**result, "status": "success", "analysis": analysis, "evidence": evidence}
