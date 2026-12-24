"""以模拟数据验证已确认的多模态协议。"""

import json

import pytest

from gca_engine.engagement.multimodal.protocols import (
    ANALYSIS_STATUSES,
    BEHAVIOR_TYPES,
    EMOTION_LABELS,
    HINT_INPUT_FIELDS,
    HintOutput,
    MultimodalResult,
    validate_hint_input_fields,
    validate_result_envelope,
)
from gca_engine.engagement.protocols import EngagementDimensionResult
from gca_engine.schemas import AnalysisStatus

TIMESTAMP = "2026-12-09T10:00:00+08:00"


def _result(dimension):
    analysis, evidence = {
        "emotional": ({"emotion_label": "interest", "description": "关注讨论"}, ["正视发言者"]),
        "behavioral": (
            dict.fromkeys((*BEHAVIOR_TYPES, "behavior_changes")),
            [
                {
                    "frame_index": 1,
                    "timestamp": "00:03",
                    "behavior_type": "listening_behavior",
                    "description": "面向发言人",
                }
            ],
        ),
        "cognitive": (
            {"cognitive_types": ["questioning"], "description": "询问原因"},
            [
                {
                    "original_text": "为什么？",
                    "cognitive_type": "questioning",
                    "description": "追问原因",
                }
            ],
        ),
    }[dimension]
    return {
        "dimension": dimension,
        "student_id": "student_01",
        "timestamp": TIMESTAMP,
        "status": "success",
        "analysis": analysis,
        "evidence": evidence,
    }


@pytest.mark.parametrize("dimension", ["emotional", "behavioral", "cognitive"])
def test_success_result_round_trip(dimension):
    payload = _result(dimension)
    result = MultimodalResult.from_json(json.dumps(payload))
    assert result.to_dict() == payload
    assert MultimodalResult.from_dict(result.to_dict()) == result


def test_emotional_labels_match_emotional_module():
    # 词表取自情感模块 PR #116，协议分支可独立运行。
    assert set(EMOTION_LABELS) == {
        "interest",
        "enjoyment",
        "confusion",
        "frustration",
        "boredom",
        "anxiety",
        "sadness",
        "anger",
        "neutral",
    }


def test_emotional_neutral_round_trip_without_evidence():
    payload = _result("emotional")
    payload["analysis"] = {"emotion_label": "neutral", "description": "无明显情绪表现"}
    payload["evidence"] = []
    assert MultimodalResult.from_json(json.dumps(payload)).to_dict() == payload


def test_emotional_no_input_envelope():
    # 仅检查情感模块当前样例的外层，模块私有空值须由统一入口转换。
    payload = _result("emotional")
    payload["status"] = "no_input"
    payload["analysis"] = {"emotion_label": None, "description": "没有可用画面帧"}
    payload["evidence"] = []
    validate_result_envelope(payload)
    with pytest.raises(ValueError, match="非成功状态"):
        MultimodalResult.from_dict(payload)


@pytest.mark.parametrize("dimension", ["emotional", "behavioral", "cognitive"])
@pytest.mark.parametrize(
    "field", ["dimension", "student_id", "timestamp", "status", "analysis", "evidence"]
)
def test_outer_fields_are_required(dimension, field):
    payload = _result(dimension)
    del payload[field]
    with pytest.raises(ValueError):
        MultimodalResult.from_dict(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("dimension", "emotion"),
        ("dimension", "behavior"),
        ("dimension", "hint"),
        ("status", "ok"),
        ("status", "failed"),
        ("student_id", 1),
        ("student_id", ""),
        ("timestamp", "2026-12-09"),
        ("timestamp", "2026-02-30T10:00:00Z"),
        ("timestamp", "2026-12-09T10:00:00+01:99"),
        ("timestamp", "2026-12-09x10:00:00Z"),
        ("analysis", []),
        ("evidence", {}),
    ],
)
def test_invalid_outer_values(field, value):
    payload = _result("cognitive")
    payload[field] = value
    with pytest.raises(ValueError):
        MultimodalResult.from_dict(payload)


@pytest.mark.parametrize(
    "timestamp", [TIMESTAMP, "2026-12-09T02:00:00Z", "2026-12-09T10:00:00.125"]
)
def test_iso_timestamps(timestamp):
    payload = _result("behavioral")
    payload["timestamp"] = timestamp
    assert MultimodalResult.from_dict(payload).timestamp == timestamp


@pytest.mark.parametrize("status", ANALYSIS_STATUSES)
def test_all_documented_statuses_are_recognized_in_envelope(status):
    # 内容仅用于检查已确认的外层，不是非成功状态的 JSON 示例。
    payload = _result("cognitive")
    payload["status"] = status
    validate_result_envelope(payload)


@pytest.mark.parametrize(
    ("dimension", "area", "field", "value"),
    [
        ("emotional", "analysis", "emotion_label", "happy"),
        ("emotional", "analysis", "description", 10),
        ("emotional", "analysis", "description", ""),
        ("emotional", "evidence", 0, {"description": "非字符串"}),
        ("emotional", "evidence", 0, " \t"),
        ("behavioral", "analysis", "communication_behavior", 1),
        ("behavioral", "evidence[0]", "frame_index", True),
        ("behavioral", "evidence[0]", "frame_index", 1.5),
        ("behavioral", "evidence[0]", "frame_index", -1),
        ("behavioral", "evidence[0]", "frame_index", 0),
        ("behavioral", "evidence[0]", "timestamp", 3),
        ("behavioral", "evidence[0]", "timestamp", ""),
        ("behavioral", "evidence[0]", "behavior_type", "behavior_changes"),
        ("behavioral", "evidence[0]", "description", " \t"),
        ("cognitive", "analysis", "cognitive_types", "questioning"),
        ("cognitive", "analysis", "cognitive_types", ["response"]),
        ("cognitive", "analysis", "cognitive_types", ["questioning", "reflection"]),
        ("cognitive", "evidence[0]", "cognitive_type", "reflection"),
        ("cognitive", "evidence[0]", "original_text", " "),
        ("cognitive", "evidence[0]", "description", ""),
    ],
)
def test_invalid_dimension_content(dimension, area, field, value):
    payload = _result(dimension)
    content = payload["evidence"][0] if area == "evidence[0]" else payload[area]
    content[field] = value
    with pytest.raises(ValueError):
        MultimodalResult.from_dict(payload)


@pytest.mark.parametrize(
    ("dimension", "area", "field"),
    [
        ("emotional", "analysis", "emotion_label"),
        ("behavioral", "analysis", "behavior_changes"),
        ("behavioral", "evidence", "description"),
        ("cognitive", "analysis", "description"),
        ("cognitive", "evidence", "original_text"),
    ],
)
def test_required_nested_fields(dimension, area, field):
    payload = _result(dimension)
    content = payload[area][0] if area == "evidence" else payload[area]
    del content[field]
    with pytest.raises(ValueError):
        MultimodalResult.from_dict(payload)


@pytest.mark.parametrize("raw", ["[]", "{", '{"x": NaN}', '{"x": 1, "x": 2}'])
def test_malformed_json_is_rejected(raw):
    with pytest.raises(ValueError):
        MultimodalResult.from_json(raw)


def test_existing_engagement_and_gca_statuses_still_apply():
    old = EngagementDimensionResult(dimension="cognitive", status="insufficient")
    assert old.to_dict()["status"] == "insufficient"
    assert AnalysisStatus.EMPTY_TRANSCRIPT.value == "empty_transcript"
    payload = _result("cognitive")
    payload["status"] = old.status
    with pytest.raises(ValueError):
        MultimodalResult.from_dict(payload)


def test_documented_hint_input_fields():
    payload = {
        "group_id": "group_01",
        "discussion_topic": "模拟讨论",
        "stage": "小组讨论阶段",
        "trigger_reason": ["缺少互动回应"],
        "gca_metrics": {"existing_metrics": {}, "time_window": "当前统计窗口"},
        "emotion_result": _result("emotional"),
        "behavior_result": _result("behavioral"),
        "cognitive_result": _result("cognitive"),
        "discussion_context": "模拟发言",
        "recent_hints": [],
    }
    assert set(payload) == set(HINT_INPUT_FIELDS)
    validate_hint_input_fields(payload)
    with pytest.raises(ValueError):
        validate_hint_input_fields({**payload, "trigger_reason": "缺少互动回应"})
    with pytest.raises(ValueError):
        validate_hint_input_fields({**payload, "unrecognized": "未知字段"})


@pytest.mark.parametrize(("field", "value"), [("gca_metrics", []), ("recent_hints", {})])
def test_hint_input_rejects_incorrect_container_types(field, value):
    with pytest.raises(ValueError, match=field):
        validate_hint_input_fields({field: value})


def test_hint_input_field_check_allows_omitted_and_empty_fields():
    validate_hint_input_fields({})
    validate_hint_input_fields({"gca_metrics": {}, "recent_hints": []})
    validate_hint_input_fields({"gca_metrics": None, "recent_hints": None})


_GENERATED_HINT = {
    "status": "generated",
    "trigger_reason": ["缺少互动回应"],
    "hint_content": "请各组员补充看法和理由。",
    "target": "group",
    "evidence": ["模拟讨论中缺少直接回应。"],
    "priority": "medium",
}


@pytest.mark.parametrize(
    "payload",
    [
        _GENERATED_HINT,
        {
            **_GENERATED_HINT,
            "hint_content": "请补充你的看法和理由。",
            "target": "student",
        },
        {
            "status": "no_hint",
            "trigger_reason": [],
            "hint_content": "",
            "target": "none",
            "evidence": [],
            "priority": "none",
        },
    ],
)
def test_hint_output_round_trip(payload):
    assert HintOutput.from_json(json.dumps(payload)).to_dict() == payload


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hint_content", " \t"),
        ("trigger_reason", []),
        ("trigger_reason", ["缺少互动回应", " "]),
        ("evidence", []),
        ("evidence", ["模拟讨论中缺少直接回应。", " "]),
        ("target", "none"),
    ],
)
def test_generated_hint_requires_content_reasons_evidence_and_target(field, value):
    with pytest.raises(ValueError, match=field):
        HintOutput.from_dict({**_GENERATED_HINT, field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "success"),
        ("target", "student"),
        ("priority", "low"),
        ("hint_content", "建议"),
        ("trigger_reason", ["原因"]),
        ("evidence", ["证据"]),
        ("evidence", {}),
    ],
)
def test_no_hint_requires_documented_empty_structure(field, value):
    payload = HintOutput("no_hint", [], "", "none", [], "none").to_dict()
    payload[field] = value
    with pytest.raises(ValueError):
        HintOutput.from_dict(payload)
