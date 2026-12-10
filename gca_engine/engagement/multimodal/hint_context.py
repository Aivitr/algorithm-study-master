"""Select evidence for an existing Hint candidate."""

from collections.abc import Iterable
from typing import Any


def with_multimodal_evidence(
    candidate: dict[str, Any],
    results: Iterable[dict[str, Any]],
    *,
    meeting_id: str,
    dimensions: tuple[str, ...],
) -> dict[str, Any]:
    """Enrich a triggered candidate using results from the caller's current window."""
    if not candidate.get("trigger_reason"):
        return candidate
    target_type = candidate.get("target_type")
    if target_type not in ("student", "group"):
        return candidate

    observations = []
    for result in results:
        if result["meeting_id"] != meeting_id:
            continue
        student_id = result["student_id"]
        if target_type == "student" and student_id != str(candidate.get("target_user_id")):
            continue
        for name in dimensions:
            dimension = result["dimensions"].get(name)
            if dimension and dimension["status"] == "success" and dimension["evidence"]:
                observations.append(dimension)

    if not observations:
        return candidate
    evidence = {**(candidate.get("evidence") or {}), "multimodal": observations}
    return {**candidate, "evidence": evidence}
