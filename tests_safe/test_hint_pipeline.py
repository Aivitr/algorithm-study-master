"""Hint 生产链路测试：生成重接（reserve→generate→complete）与评估闭环。

不测岳柔的触发规则（已有 test_hint_* 覆盖），只测成员二新接上的两段：
- generate_pending_hints 从旧 LLM 路径切到 reserve_hint → generate_hint → complete_hint；
- evaluate_sent_hints 把已发送的认知提示评估落库，partial/unresolved 时追加二轮。
"""

import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from app.core import database
from app.models import AnalysisRun, Base, HintLog, Meeting, Transcript
from app.services import hint_candidate_service as hcs
from app.services import hint_evaluation_loop as loop
from gca_engine.engagement.hint_contracts import HintContext
from gca_engine.engagement.multimodal.client import ModelClient

START = datetime(2026, 1, 2, 10, 0, 0)

# 30～80 字、无姓名/编号/阈值词、单个问号以内的安全引导语（生成侧校验会过）。
CONTENT = "请结合刚才讨论里的具体观点，用自己的话补充一个能支持该观点的例子，并说明理由。"


@pytest.fixture(scope="session")
def _schema():
    from fixtures import seed_all

    Base.metadata.create_all(database.engine)
    with database.SessionLocal() as db:
        seed_all(db)


@pytest.fixture
def running(_schema):
    """一个已开始、进行中的课堂，返回 (db, meeting_id)。"""
    with database.SessionLocal() as db:
        m = Meeting(
            class_code="hint-pipeline",
            teacher_id=1,
            status="running",
            topic="讨论",
            started_at=START,
        )
        db.add(m)
        db.commit()
        mid = m.id
        try:
            yield db, mid
        finally:
            db.rollback()
            db.query(AnalysisRun).filter_by(meeting_id=mid).delete()
            db.query(HintLog).filter_by(meeting_id=mid).delete()
            db.query(Transcript).filter_by(meeting_id=mid).delete()
            db.query(Meeting).filter_by(id=mid).delete()
            db.commit()


def _gen_client(target="group"):
    """生成侧假客户端：回显 trigger_reason，保证 generated 校验通过。"""
    client = Mock(spec=ModelClient)

    def _complete(system, user, required_fields=None):
        return {
            "status": "generated",
            "trigger_reason": json.loads(user)["trigger_reason"],
            "target": target,
            "hint_content": CONTENT,
            "evidence": ["T1"],
            "priority": "medium",
        }

    client.complete_json.side_effect = _complete
    return client


# ── 生成重接 ──
def test_generate_pending_hints_reserves_and_completes(running, monkeypatch):
    db, mid = running
    ctx = HintContext(
        meeting_id=str(mid),
        meeting_status="running",
        now=230.0,
        utterances=[
            {
                "utterance_id": "t1",
                "student_id": "2",
                "text": "先说观点",
                "timestamp": 10.0,
                "end_time": None,
                "relevance_score": None,
                "relevance_status": "missing",
            }
        ],
    )
    candidate = dict(
        meeting_id=str(mid),
        hint_type="discussion_stall",
        target_type="group",
        target_user_id=None,
        window={"start_second": 100.0, "end_second": 230.0},
        trigger_reason="课堂安静",
        evidence={"silence_seconds": 130},
        data_status="ok",
        generated_at=230.0,
        dedupe_key=f"discussion_stall:{mid}:group",
        evidence_ids=[],
        round_number=1,
        parent_hint_id=None,
    )
    monkeypatch.setattr(
        hcs,
        "evaluate_hint_candidates",
        lambda *a, **k: {"status": "success", "context": ctx, "candidates": [candidate]},
    )

    pending = hcs.generate_pending_hints(db, mid, client=_gen_client())

    assert len(pending) == 1
    row = db.query(HintLog).filter_by(id=pending[0]["hint_id"]).first()
    assert row.source == "multimodal"
    assert row.status == "candidate"
    assert row.hint_type == "discussion_stall"
    assert row.text == CONTENT


# ── 评估闭环：partial → 落库 + 追加二轮 ──
def test_evaluate_sent_hints_saves_and_follows_up(running):
    db, mid = running
    for secs, text in [
        (120.0, "我补充一个例子来说明"),
        (180.0, "原因是光合作用需要光照"),
        (240.0, "综上我认为这个观点正确"),
    ]:
        db.add(
            Transcript(
                meeting_id=mid,
                user_id=2,
                content=text,
                timestamp=START + timedelta(seconds=secs),
                created_at=START + timedelta(seconds=secs),
                relevance_score=80,
            )
        )
    first = HintLog(
        meeting_id=mid,
        dedupe_key=f"cognitive_deepening:{mid}:student:2",
        hint_type="cognitive_deepening",
        target_type="student",
        target_user_id="2",
        trigger_reason="需要论据",
        text="你能举个例子说明吗？",
        source="multimodal",
        round_number=1,
        parent_hint_id=None,
        status="sent",
        sent_at=START + timedelta(seconds=60),
    )
    db.add(first)
    db.commit()

    client = Mock(spec=ModelClient)

    def _complete(system, user, required_fields=None):
        rf = tuple(required_fields or ())
        if "citations" in rf:
            # 评估：返回 partial + 一条指向第一条回复的引用。
            payload = json.loads(user)
            quote = payload["responses"][0]["text"][:2]
            return {
                "status": "partial",
                "reason": "依据后续发言",
                "citations": [{"turn": 1, "quote": quote}],
            }
        # 生成（二轮）：回显 trigger_reason。
        return {
            "status": "generated",
            "trigger_reason": json.loads(user)["trigger_reason"],
            "target": "student",
            "hint_content": CONTENT,
            "evidence": ["T2"],
            "priority": "medium",
        }

    client.complete_json.side_effect = _complete

    results = loop.evaluate_sent_hints(db, mid, client=client)

    assert len(results) == 1
    assert results[0]["evaluation_status"] == "partial"
    assert results[0]["next_action"] == "deepen"

    saved = db.query(HintLog).filter_by(id=first.id).first()
    assert saved.evaluation_status == "partial"
    assert saved.evidence["evaluation"]["next_action"] == "deepen"

    followup = (
        db.query(HintLog)
        .filter(HintLog.meeting_id == mid, HintLog.parent_hint_id == first.id)
        .first()
    )
    assert followup is not None
    assert followup.round_number == 2
    assert followup.hint_type == "cognitive_deepening"
    assert followup.source == "multimodal"
    assert followup.status == "candidate"


# ── 评估闭环：有效发言不足三条 → 等待，不写终态 ──
def test_evaluate_sent_hints_waits_without_enough_responses(running):
    db, mid = running
    db.add(
        Transcript(
            meeting_id=mid,
            user_id=2,
            content="只有一条后续发言",
            timestamp=START + timedelta(seconds=120),
            created_at=START + timedelta(seconds=120),
            relevance_score=80,
        )
    )
    first = HintLog(
        meeting_id=mid,
        dedupe_key=f"cognitive_deepening:{mid}:student:2",
        hint_type="cognitive_deepening",
        target_type="student",
        target_user_id="2",
        trigger_reason="需要论据",
        text="你能举个例子说明吗？",
        source="multimodal",
        round_number=1,
        parent_hint_id=None,
        status="sent",
        sent_at=START + timedelta(seconds=60),
    )
    db.add(first)
    db.commit()

    results = loop.evaluate_sent_hints(db, mid, client=None)

    assert results == []
    assert db.query(HintLog).filter_by(id=first.id).first().evaluation_status is None
