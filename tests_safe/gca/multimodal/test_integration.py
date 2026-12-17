from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from unittest.mock import Mock

from gca_engine.engagement.multimodal.analyzer import analyze_multimodal
from gca_engine.engagement.multimodal.client import ModelError
from gca_engine.engagement.multimodal.hint_context import with_multimodal_evidence

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def dimension(name, student="52"):
    from .test_protocols import _result

    return {
        **_result(name),
        "dimension": name,
        "student_id": student,
        "timestamp": NOW.isoformat(),
        "status": "success",
    }


@dataclass
class FakeResult:
    """模拟认知模块返回的 MultimodalResult 形态。"""

    dimension: str
    student_id: str
    timestamp: str
    status: str
    analysis: dict
    evidence: list

    def to_dict(self):
        return asdict(self)


class CognitiveNoInput(ValueError):
    pass


class CognitiveModelError(ValueError):
    pass


def analyze(student="52", **calls):
    return analyze_multimodal(
        meeting_id="117",
        student_id=student,
        timestamp=NOW,
        behavioral=lambda: dimension("behavioral", student),
        **calls,
    )


def test_dimension_failure_isolated():
    emotional = Mock(side_effect=ModelError("timeout"))
    cognitive = Mock(return_value=dimension("cognitive"))
    results = analyze(emotional=emotional, cognitive=cognitive)["dimensions"]
    assert results["emotional"]["status"] == "error"
    assert results["emotional"]["evidence"] == []
    assert results["behavioral"] == dimension("behavioral")
    assert results["cognitive"] == dimension("cognitive")


def test_missing_or_mismatched_dimension():
    results = analyze(cognitive=lambda: dimension("cognitive", "53"))["dimensions"]
    assert results["emotional"]["status"] == "no_input"
    assert results["cognitive"]["status"] == "error"
    assert results["behavioral"]["status"] == "success"


def test_candidate_evidence_is_scoped_to_meeting_student_and_dimension():
    candidate = {
        "trigger_reason": "低参与",
        "target_type": "student",
        "target_user_id": "52",
        "evidence": {"source": "GCA"},
    }
    results = [analyze("53"), {**analyze(), "meeting_id": "130"}, analyze()]
    adapted = with_multimodal_evidence(
        candidate, results, meeting_id="117", dimensions=("behavioral",)
    )
    assert adapted["evidence"] == {"source": "GCA", "multimodal": [dimension("behavioral")]}
    assert candidate["evidence"] == {"source": "GCA"}


def test_no_trigger_does_not_attach_evidence():
    candidate = {"target_type": "group"}
    assert (
        with_multimodal_evidence(
            candidate, [analyze()], meeting_id="117", dimensions=("behavioral",)
        )
        == candidate
    )


def test_dataclass_dimension_result_is_converted():
    dataclass_result = FakeResult(
        dimension="cognitive",
        student_id="52",
        timestamp=NOW.isoformat(),
        status="success",
        analysis={"cognitive_types": [], "description": "无充分认知证据"},
        evidence=[],
    )
    results = analyze(cognitive=lambda: dataclass_result)["dimensions"]
    assert isinstance(results["cognitive"], dict)
    assert results["cognitive"]["dimension"] == "cognitive"
    assert results["cognitive"]["status"] == "success"
    assert results["cognitive"]["analysis"] == {
        "cognitive_types": [],
        "description": "无充分认知证据",
    }


def test_no_input_exception_becomes_no_input_envelope():
    results = analyze(cognitive=Mock(side_effect=CognitiveNoInput()))["dimensions"]
    assert results["cognitive"]["status"] == "no_input"
    assert results["cognitive"]["evidence"] == []
    assert results["behavioral"]["status"] == "success"


def test_dimension_value_error_becomes_error_envelope():
    results = analyze(cognitive=Mock(side_effect=CognitiveModelError("失败")))["dimensions"]
    assert results["cognitive"]["status"] == "error"
    assert results["cognitive"]["evidence"] == []
    assert results["behavioral"]["status"] == "success"


def test_timestamp_variants_count_as_same_instant():
    with_micros = NOW.replace(microsecond=123456).isoformat()
    truncated = {**dimension("behavioral"), "timestamp": NOW.replace(microsecond=0).isoformat()}
    results = analyze_multimodal(
        meeting_id="117",
        student_id="52",
        timestamp=NOW.replace(microsecond=123456),
        behavioral=lambda: truncated,
    )["dimensions"]
    assert with_micros != truncated["timestamp"]
    assert results["behavioral"]["status"] == "success"


def test_different_instant_is_rejected():
    shifted = {**dimension("behavioral"), "timestamp": "2026-12-10T00:01:00+00:00"}
    results = analyze_multimodal(
        meeting_id="117",
        student_id="52",
        timestamp=NOW,
        behavioral=lambda: shifted,
    )["dimensions"]
    assert results["behavioral"]["status"] == "error"


def test_real_multimodal_result_dataclass_is_accepted():
    from gca_engine.engagement.multimodal.protocols import MultimodalResult

    result = MultimodalResult(
        dimension="cognitive",
        student_id="52",
        timestamp=NOW.isoformat(),
        status="success",
        analysis={
            "cognitive_types": ["questioning"],
            "description": "追问实验结果差异",
        },
        evidence=[
            {
                "original_text": "为什么两组实验结果不同？",
                "cognitive_type": "questioning",
                "description": "明确询问两组结果出现差异的原因",
            }
        ],
    )
    cognitive = analyze_multimodal(
        meeting_id="117",
        student_id="52",
        timestamp=NOW,
        behavioral=lambda: dimension("behavioral"),
        cognitive=lambda: result,
    )["dimensions"]["cognitive"]
    assert cognitive["status"] == "success"
    assert cognitive["analysis"]["cognitive_types"] == ["questioning"]


def test_real_cognitive_no_input_maps_to_no_input():
    from gca_engine.engagement.multimodal.cognitive import analyze_cognitive

    def cognitive():
        analyze_cognitive(
            meeting_id="117",
            student_id="52",
            timestamp=NOW.isoformat(),
            utterances=[],
            original_text_by_id={},
            verified_speaker_by_id={},
            request_model=Mock(),
        )

    results = analyze(cognitive=cognitive)["dimensions"]
    assert results["cognitive"]["status"] == "no_input"


def test_no_evidence_is_success_without_hint():
    from gca_engine.engagement.multimodal.cognitive import CognitiveNoEvidence

    result = analyze(cognitive=Mock(side_effect=CognitiveNoEvidence()))
    item = result["dimensions"]["cognitive"]
    assert (
        item["status"] == "success"
        and item["analysis"]["cognitive_types"] == []
        and item["evidence"] == []
    )
    candidate = {"trigger_reason": "讨论停滞", "target_type": "group"}
    assert (
        with_multimodal_evidence(candidate, [result], meeting_id="117", dimensions=("cognitive",))
        == candidate
    )


def test_failure_envelopes_roundtrip():
    import json

    from gca_engine.engagement.multimodal.protocols import MultimodalResult

    failed = {**dimension("emotional"), "status": "error", "error": {"message": "private"}}
    results = analyze(emotional=lambda: failed)["dimensions"]
    for name, status in (("emotional", "error"), ("cognitive", "no_input")):
        item = results[name]
        assert item["status"] == status and item["analysis"] == {} and item["evidence"] == []
        assert "error" not in item
        assert MultimodalResult.from_json(json.dumps(item)).to_dict() == item


def test_malformed_success_is_isolated():
    results = analyze(emotional=lambda: {**dimension("emotional"), "analysis": {}})["dimensions"]
    assert results["emotional"]["status"] == "error"
    assert results["behavioral"]["status"] == "success"


def test_all_missing():
    result = analyze_multimodal(meeting_id="117", student_id="52", timestamp=NOW, behavioral=None)
    assert all(d["status"] == "no_input" for d in result["dimensions"].values())
