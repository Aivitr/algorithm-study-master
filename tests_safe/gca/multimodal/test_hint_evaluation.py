from datetime import datetime
from unittest.mock import Mock

import pytest

from app.services.hint_evaluation import (
    _assess_responses,
    _evaluate_sent,
    _followup,
    _next_action,
    _responses,
    collect_cognitive,
)
from gca_engine.engagement.hint_contracts import HintContext
from gca_engine.engagement.multimodal.client import ModelClient, ModelError


@pytest.fixture
def hint():
    return dict(
        id=9,
        meeting_id=1,
        hint_type="cognitive_deepening",
        target_user_id=2,
        status="sent",
        sent_at=10,
        created_at=5,
        round_number=1,
    )


def turn(i, **changes):
    return dict(student_id="2", timestamp=i, text="原话", utterance_id=str(i)) | changes


@pytest.fixture
def ctx():
    return dict(
        meeting_id="1",
        utterances=[turn(i) for i in (20, 14, 12, 12, 11, 10, 9)]
        + [
            turn(13, text=" "),
            turn(15, is_teacher=True),
            turn(16, student_id="3"),
            turn(17, meeting_id=2),
            turn(18, is_valid=False),
            turn(19, timestamp=float("nan")),
        ],
    )


def test_target_cognitive(ctx):
    def label(i, **changes):
        return (
            dict(student_id=2, utterance_id=i, cognitive_types=["reflection"], status="success")
            | changes
        )

    ctx["cognitive_results"] = [
        label(20),
        label(11),
        label(11),
        label(12, status="error"),
        label(13),
        label(14, student_id="3"),
        label(15),
        label(16),
        label(17),
        label(18),
        label(10, cognitive_types=[]),
        label(9, evidence=[]),
        label(100),
    ]
    assert collect_cognitive(ctx, 2) == [label(11), label(20)]


def test_collect_cognitive_real_structure():
    """岳柔真实 cognitive_results 结构：无 evidence 键，student_id/utterance_id 为字符串。

    _get(r, "evidence", True) 靠默认值兜住；description 只是被忽略，不影响收集。
    空标签、非 success、跨会议/越界的记录都要被排除。
    """
    ctx = HintContext(
        meeting_id="117",
        meeting_status="running",
        now=40.0,
        utterances=[
            dict(student_id="52", utterance_id="201", text="观点一", timestamp=10.0),
            dict(student_id="52", utterance_id="202", text="观点二", timestamp=20.0),
            dict(student_id="52", utterance_id="203", text="观点三", timestamp=30.0),
        ],
        cognitive_results=[
            {
                "student_id": "52",
                "utterance_id": "201",
                "cognitive_types": ["opinion_expression"],
                "description": "表达观点",
                "status": "success",
            },
            {
                "student_id": "52",
                "utterance_id": "202",
                "cognitive_types": ["reflection"],
                "description": "反思",
                "status": "success",
            },
            {
                "student_id": "52",
                "utterance_id": "203",
                "cognitive_types": [],
                "description": "无标签",
                "status": "success",
            },
            {
                "student_id": "52",
                "utterance_id": "204",
                "cognitive_types": ["opinion_expression"],
                "description": "非成功",
                "status": "error",
            },
            {
                "student_id": "52",
                "utterance_id": "205",
                "cognitive_types": ["opinion_expression"],
                "description": "别班",
                "status": "success",
                "meeting_id": "118",
            },
        ],
    )
    assert [r["utterance_id"] for r in collect_cognitive(ctx, "52")] == ["201", "202"]


def test_first_three_without_guessing(ctx, hint):
    assert _evaluate_sent(hint, ctx) == (None, None, ["11", "12", "14"])
    ctx["utterances"].append(turn(11, student_id="3"))
    assert [r["timestamp"] for r in _responses(ctx, 2, 10)] == [12, 14, 20]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_insufficient(ctx, hint, count):
    ctx["utterances"] = [turn(i) for i in range(9, 11 + count)]
    status, action, ids = _evaluate_sent(hint, ctx, assessment="partial", final=True)
    assert (status, action, len(ids)) == ("insufficient", "stop", count)


@pytest.mark.parametrize(
    "status,action",
    [
        ("resolved", "end"),
        ("partial", "deepen"),
        ("unresolved", "retry_easier"),
        ("not_required", "end"),
    ],
)
def test_two_rounds(ctx, hint, status, action):
    result, task, ids = _evaluate_sent(hint, ctx, assessment=status)
    assert (result, task) == (status, action)
    evaluation = dict(
        hint_id=9, round_number=1, evaluation_status=result, next_action=task, evidence_ids=ids
    )
    if action == "end":
        assert _followup(hint, evaluation) is None
        return
    number, parent, strategy = _followup(hint, evaluation)
    assert (number, parent, strategy) == (2, 9, action)
    second = hint | dict(id=10, parent_hint_id=parent, round_number=number, sent_at=15)
    ctx["utterances"].extend([turn(21), turn(22)])
    assert _evaluate_sent(second, ctx, assessment=status) == (status, "end", ["20", "21", "22"])
    assert _followup(second, evaluation | dict(hint_id=10, round_number=2)) is None
    for changes in (dict(hint_id=8), dict(evidence_ids=["1", "2", "2"]), dict(next_action="stop")):
        assert _followup(hint, evaluation | changes) is None


@pytest.mark.parametrize(
    "changes",
    [
        dict(status="candidate"),
        dict(meeting_id=9),
        dict(sent_at=None),
        dict(sent_at=datetime(2026, 1, 1)),
        dict(round_number=2),
        dict(target_user_id=None),
    ],
)
def test_invalid(hint, ctx, changes):
    with pytest.raises(ValueError):
        _evaluate_sent(hint | changes, ctx)


def test_invalid_transitions():
    with pytest.raises(ValueError):
        _next_action(3, "partial")
    with pytest.raises(ValueError):
        _next_action(1, "unknown")


def test_wait_then_resume(ctx, hint):
    client = Mock(spec=ModelClient)
    hint["text"] = "为什么要排队？"
    ctx["utterances"] = [turn(11), turn(12)]
    assert _assess_responses(hint, ctx, client=client)[:2] == (None, None)
    assert _assess_responses(hint, ctx, client=client, final=True)[:2] == ("insufficient", "stop")
    client.complete_json.assert_not_called()
    ctx["utterances"].append(turn(13))
    client.complete_json.return_value = dict(status=None, reason="原文含混", citations=[])
    assert _assess_responses(hint, ctx, client=client) == (
        None,
        None,
        ["11", "12", "13"],
        "原文含混",
        [],
    )
    client.complete_json.assert_called_once()


def test_missing_sent_text(ctx, hint):
    client = Mock(spec=ModelClient)
    hint["original_text"] = "未确认的原稿"
    assert _assess_responses(hint, ctx, client=client)[:2] == (None, None)
    client.complete_json.assert_not_called()


@pytest.mark.parametrize(
    "error,code",
    [
        (TimeoutError(), "timeout"),
        (ModelError("server_error"), "server_error"),
        (ConnectionError(), "connection_error"),
    ],
)
def test_evaluation_failure(ctx, hint, error, code):
    client = Mock(spec=ModelClient)
    client.complete_json.side_effect = error
    with pytest.raises(ModelError, match=code):
        _assess_responses(hint | dict(text="举例"), ctx, client=client)


@pytest.mark.parametrize(
    "change",
    [
        dict(status="failed"),
        dict(reason=" "),
        dict(citations=[]),
        dict(citations=[dict(turn=4, quote="原话")]),
        dict(citations=[dict(turn=True, quote="原话")]),
        dict(citations=[dict(turn=1, quote="伪造")]),
        dict(extra=True),
    ],
)
def test_invalid_evaluation(ctx, hint, change):
    client = Mock(spec=ModelClient)
    client.complete_json.return_value = (
        dict(status="unresolved", reason="没有举例", citations=[dict(turn=1, quote="原话")])
        | change
    )
    with pytest.raises(ModelError, match="invalid_output"):
        _assess_responses(hint | dict(text="举例"), ctx, client=client)


@pytest.mark.parametrize(
    "mismatch", [{"meeting_id": 9}, {"target_user_id": 3}, {"status": "ignored"}]
)
def test_second_round_wrong_parent(hint, ctx, mismatch):
    ctx["hint_history"] = [hint | mismatch]
    second = hint | dict(id=10, round_number=2, parent_hint_id=9, text="请说明原因")
    client = Mock(spec=ModelClient)
    with pytest.raises(ValueError, match="首轮记录"):
        _assess_responses(second, ctx, client=client)
    client.complete_json.assert_not_called()
