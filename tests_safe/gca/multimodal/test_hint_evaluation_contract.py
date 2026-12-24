"""evaluate_hint_effect / build_followup_candidate 的正式契约测试。

用岳柔的真实 HintContext / HintEvaluation / HintCandidate 跑成员二的两个正式出口，
证明映射到正式 dataclass 成立，且与现有内部逻辑（_evaluate_sent / _followup）一致。
"""

from unittest.mock import Mock

import pytest

from app.services.hint_evaluation import build_followup_candidate, evaluate_hint_effect
from gca_engine.engagement.hint_contracts import HintContext, HintEvaluation
from gca_engine.engagement.multimodal.client import ModelClient
from gca_engine.engagement.protocols import HintCandidate


def _utterance(i, sid="2", **changes):
    return {
        "utterance_id": str(i),
        "student_id": sid,
        "text": "原话",
        "timestamp": float(i),
        "end_time": None,
        "relevance_score": None,
        "relevance_status": "missing",
    } | changes


def _ctx(utterances=None):
    return HintContext(
        meeting_id="1",
        meeting_status="running",
        now=40.0,
        utterances=utterances or [_utterance(i) for i in (20, 14, 12, 11, 10, 9)],
    )


def _hint(**changes):
    return (
        dict(
            id=9,
            meeting_id="1",
            hint_type="cognitive_deepening",
            target_type="student",
            target_user_id="2",
            status="sent",
            sent_at=10,
            round_number=1,
            parent_hint_id=None,
            text="为什么要排队？",
        )
        | changes
    )


def test_evaluate_not_required():
    group = dict(
        id=5,
        meeting_id="1",
        hint_type="discussion_stall",
        target_type="group",
        target_user_id=None,
        status="sent",
        round_number=1,
    )
    out = evaluate_hint_effect(group, _ctx())
    assert isinstance(out, HintEvaluation)
    assert (out.evaluation_status, out.next_action) == ("not_required", "end")
    assert out.hint_id == 5
    assert out.evidence_ids == []


def test_evaluate_waiting_without_client():
    # 未收齐三条且未截止：即使没有 client 也应返回 None（等待），而不是报错。
    assert evaluate_hint_effect(_hint(), _ctx([_utterance(11), _utterance(12)])) is None


def test_evaluate_insufficient_on_final():
    out = evaluate_hint_effect(_hint(), _ctx([_utterance(11), _utterance(12)]), final=True)
    assert isinstance(out, HintEvaluation)
    assert (out.evaluation_status, out.next_action) == ("insufficient", "stop")
    assert out.round_number == 1


@pytest.mark.parametrize(
    "status,action",
    [("resolved", "end"), ("partial", "deepen"), ("unresolved", "retry_easier")],
)
def test_evaluate_assessment(status, action):
    out = evaluate_hint_effect(_hint(), _ctx(), assessment=status)
    assert isinstance(out, HintEvaluation)
    assert (out.evaluation_status, out.next_action) == (status, action)
    assert out.hint_id == 9
    assert out.round_number == 1
    assert out.evidence_ids == ["11", "12", "14"]


def test_evaluate_model_path():
    client = Mock(spec=ModelClient)
    client.complete_json.return_value = dict(
        status="partial", reason="缺一个理由", citations=[dict(turn=1, quote="原话")]
    )
    out = evaluate_hint_effect(_hint(), _ctx(), client=client)
    assert isinstance(out, HintEvaluation)
    assert (out.evaluation_status, out.next_action) == ("partial", "deepen")
    assert out.evaluation_reason == "缺一个理由"
    assert out.evidence_ids == ["11", "12", "14"]


def test_evaluate_requires_client_when_ready():
    with pytest.raises(ValueError, match="ModelClient"):
        evaluate_hint_effect(_hint(), _ctx())


def test_followup_roundtrip_partial():
    evaluation = evaluate_hint_effect(_hint(), _ctx(), assessment="partial")
    candidate = build_followup_candidate(_hint(), evaluation, now_second=40.0)
    assert isinstance(candidate, HintCandidate)
    assert candidate.hint_type == "cognitive_deepening"
    assert candidate.target_type == "student"
    assert candidate.target_user_id == "2"
    assert candidate.round_number == 2
    assert candidate.parent_hint_id == 9
    assert candidate.evidence_ids == ["11", "12", "14"]
    assert candidate.generated_at == 40.0
    assert candidate.window == {"start_second": 0.0, "end_second": 40.0}
    assert candidate.data_status == "ok"
    # 二轮去重键不能沿用首轮键（首轮为 cognitive_deepening:1:student:2）。
    assert candidate.dedupe_key == "cognitive_deepening:1:student:2:round2:9"


def test_followup_none_when_resolved():
    evaluation = evaluate_hint_effect(_hint(), _ctx(), assessment="resolved")
    assert build_followup_candidate(_hint(), evaluation, now_second=40.0) is None


def test_followup_none_when_invalid_evidence():
    evaluation = HintEvaluation(
        hint_id=9,
        round_number=1,
        evaluation_status="partial",
        evaluation_reason="x",
        evidence_ids=["1", "2", "2"],
        next_action="deepen",
    )
    assert build_followup_candidate(_hint(), evaluation, now_second=40.0) is None


def test_followup_rejects_non_first_round():
    second = _hint(id=10, round_number=2, parent_hint_id=9)
    evaluation = HintEvaluation(
        hint_id=10,
        round_number=2,
        evaluation_status="partial",
        evaluation_reason="x",
        evidence_ids=["11", "12", "14"],
        next_action="end",
    )
    assert build_followup_candidate(second, evaluation, now_second=40.0) is None
