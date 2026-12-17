from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from gca_engine.engagement.multimodal.behavioral import Frame, analyze_behavioral
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig, ModelError
from gca_engine.engagement.multimodal.prompts.behavioral import FIELDS, SYSTEM_PROMPT

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


@pytest.fixture
def png():
    buffer = BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def client():
    mock = Mock(spec=ModelClient)
    mock.config = ModelConfig("test", "https://example.test/v1", "TEST_KEY", max_images=3)
    return mock


def observation(index, time):
    return {
        "frame_index": index,
        "timestamp": time,
        "behavior_type": "operation_behavior",
        "description": "手放在纸面上",
    }


@pytest.mark.parametrize("count", [1, 2])
def test_images(client, png, count):
    frames = [Frame(png, str(i)) for i in range(count)]
    evidence = [observation(i + 1, frame.timestamp) for i, frame in enumerate(frames)]
    analysis = dict.fromkeys(FIELDS)
    analysis["operation_behavior"] = "手放在纸面上"
    if count == 2:
        analysis["behavior_changes"] = "手从纸面移到旁边"
    client.complete_json.return_value = {"analysis": analysis, "evidence": evidence}

    result = analyze_behavioral(client, student_id="52", timestamp=NOW, frames=frames)

    assert result["status"] == "success"
    assert result["analysis"] == analysis
    assert result["evidence"] == evidence
    assert len(client.complete_json.call_args.kwargs["images"]) == count


def test_empty_and_invalid_images(client):
    for frames, status in [([], "no_input"), ([Frame(b"invalid", "0")], "error")]:
        result = analyze_behavioral(client, student_id="52", timestamp=NOW, frames=frames)
        assert result["status"] == status
        assert result["evidence"] == []
    client.complete_json.assert_not_called()


@pytest.mark.parametrize("code", ["timeout", "connection_error", "invalid_json", "empty_output"])
def test_model_errors(client, png, code):
    client.complete_json.side_effect = ModelError(code)
    result = analyze_behavioral(client, student_id="52", timestamp=NOW, frames=[Frame(png, "0")])
    assert result["status"] == "error"
    assert all(value is None for value in result["analysis"].values())


@pytest.mark.parametrize(
    "scenario",
    [
        "wrong_time",
        "missing_field",
        "single_frame_change",
        "wrong_index",
        "zero_index",
        "no_evidence",
        "wrong_type",
    ],
)
def test_model_output_validation(client, png, scenario):
    analysis = dict.fromkeys(FIELDS)
    analysis["operation_behavior"] = "手放在纸面上"
    evidence = [observation(1, "0")]
    if scenario == "wrong_time":
        evidence[0]["timestamp"] = "10"
    if scenario == "missing_field":
        analysis.pop("participation_behavior")
    if scenario == "single_frame_change":
        analysis["behavior_changes"] = "持续书写"
    if scenario == "zero_index":
        evidence[0]["frame_index"] = 0
    if scenario == "wrong_index":
        evidence[0]["frame_index"] = 2
    if scenario == "no_evidence":
        evidence.clear()
    if scenario == "wrong_type":
        evidence[0]["behavior_type"] = "emotional"
    client.complete_json.return_value = {"analysis": analysis, "evidence": evidence}
    result = analyze_behavioral(client, student_id="52", timestamp=NOW, frames=[Frame(png, "0")])
    assert result["status"] == "error"
    assert result["evidence"] == []


def test_prompt_guards():
    for text in (
        "低头不能直接视为不参与",
        "朝向同伴不能直接视为倾听",
        "不得推断情绪",
        "不能作为视觉证据",
        "证据不足",
    ):
        assert text in SYSTEM_PROMPT
