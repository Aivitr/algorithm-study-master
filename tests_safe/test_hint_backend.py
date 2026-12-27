"""Isolated Hint API and persistence tests, with real session authentication."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fixtures import seed_all

from app.core import database
from app.models import Base, HintLog
from app.realtime.registry import manager
from app.routers.hints import router
from app.services import hint_repository as repo


@pytest.fixture(scope="session")
def local_app():
    Base.metadata.create_all(database.engine)
    with database.SessionLocal() as db:
        seed_all(db)
    api = FastAPI()
    api.include_router(router)
    return api


@pytest.fixture
def context(seeded_ids, monkeypatch):
    from app.models import AnalysisRun, Meeting

    monkeypatch.setattr(manager, "send_to_user", AsyncMock())
    monkeypatch.setattr(manager, "broadcast_to_meeting", AsyncMock())
    with database.SessionLocal() as db:
        m = Meeting(
            class_code="hint-review",
            teacher_id=seeded_ids["teacher_id"],
            status="running",
            topic="讨论",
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
            db.query(Meeting).filter_by(id=mid).delete()
            db.commit()


def candidate(mid, key="a"):
    return dict(
        meeting_id=str(mid),
        target_type="student",
        target_user_id="2",
        hint_type="cognitive_deepening",
        dedupe_key=key,
        trigger_reason="需要论据",
        evidence_ids=["T1"],
        evidence={"private": True},
    )


def generate(db, mid, key="a", **kw):
    reservation = repo.reserve_hint(
        db, dict(candidate(mid, key), **kw), guidance_goal="补充论据", expected_response="举例"
    )
    assert reservation
    assert repo.complete_hint(
        db,
        reservation,
        dict(
            status="generated",
            target="student",
            trigger_reason=["需要论据"],
            hint_content="能举个例子吗？",
            priority="medium",
            evidence=["T1"],
        ),
    )
    return reservation


def test_edit_and_independent_review(context, client, teacher_headers, student_headers):
    db, mid = context
    first = generate(db, mid)
    other = generate(db, mid, "b")
    url = f"/api/hint-logs/{mid}?status=candidate"
    assert len(client.get(url, headers=teacher_headers).json()["logs"]) == 2
    assert client.get(url, headers=student_headers).status_code == 403
    send = f"/api/hint-logs/{first}/send"
    assert client.post(send, headers=student_headers).status_code == 403
    assert client.post(send, headers=teacher_headers, json={"teacher_edit": " "}).status_code == 422
    manager.send_to_user.assert_not_awaited()
    assert (
        client.post(send, headers=teacher_headers, json={"teacher_edit": "请解释理由"}).status_code
        == 200
    )
    manager.send_to_user.assert_awaited_once()
    assert manager.send_to_user.await_args.args[:2] == (mid, "李同学")
    payload = manager.send_to_user.await_args.args[2]
    assert payload["suggestion"] == "请解释理由" and "evidence" not in payload
    manager.broadcast_to_meeting.assert_not_awaited()
    assert client.post(f"/api/hint-logs/{other}/ignore", headers=teacher_headers).status_code == 200
    assert client.get(url, headers=teacher_headers).json()["logs"] == []
    history = client.get(url.split("?")[0], headers=teacher_headers).json()["logs"]
    assert [r["status"] for r in history] == ["ignored", "sent"]
    assert history[1]["original_text"] == "能举个例子吗？"


def test_expiry(context, client, teacher_headers):
    db, mid = context
    key = generate(db, mid)
    deadline = db.get(HintLog, key).expires_at
    assert repo.expire_hints(db, deadline - timedelta(microseconds=1), meeting_id=mid) == 0
    assert repo.expire_hints(db, deadline, meeting_id=mid) == 1
    assert client.post(f"/api/hint-logs/{key}/send", headers=teacher_headers).status_code == 409
    manager.send_to_user.assert_not_awaited()


def test_expired_without_sweeper(context, client, teacher_headers):
    db, mid = context
    key = generate(db, mid)
    db.get(HintLog, key).expires_at = datetime.now() - timedelta(seconds=1)
    db.commit()
    assert client.post(f"/api/hint-logs/{key}/send", headers=teacher_headers).status_code == 409
    assert db.get(HintLog, key).status == "expired"


def test_racing_reservations(context):
    _, mid = context
    barrier = Barrier(2)

    def reserve(_):
        with database.SessionLocal() as db:
            barrier.wait(timeout=5)
            return repo.reserve_hint(db, candidate(mid))

    with ThreadPoolExecutor(2) as workers:
        assert sum(bool(x) for x in workers.map(reserve, range(2))) == 1


def test_racing_sends(context, client, teacher_headers):
    db, mid = context
    key = generate(db, mid)
    barrier = Barrier(2)

    def send(_):
        barrier.wait(timeout=5)
        return client.post(f"/api/hint-logs/{key}/send", headers=teacher_headers).status_code

    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(send, range(2))) == [200, 409]
    manager.send_to_user.assert_awaited_once()


def test_failure(context, client, teacher_headers):
    db, mid = context
    key = repo.reserve_hint(db, candidate(mid))
    assert not repo.complete_hint(db, key, None)
    assert db.get(HintLog, key).status == "failed"
    other = generate(db, mid, "b")
    manager.send_to_user.side_effect = RuntimeError("offline")
    assert client.post(f"/api/hint-logs/{other}/send", headers=teacher_headers).status_code == 502
    assert db.get(HintLog, other).status == "failed"


def test_two_rounds(context, client, teacher_headers):
    db, mid = context
    parent = None
    for n, state, action in [(1, "partial", "deepen"), (2, "resolved", "end")]:
        key = generate(db, mid, str(n), round_number=n, parent_hint_id=parent)
        assert client.post(f"/api/hint-logs/{key}/send", headers=teacher_headers).status_code == 200
        repo.save_evaluation(
            db,
            dict(
                hint_id=key,
                round_number=n,
                evaluation_status=state,
                evaluation_reason="依据后续发言",
                evidence_ids=["T2"],
                next_action=action,
            ),
        )
        parent = key
    second, first = repo.get_hint_history(db, mid)
    assert second.parent_hint_id == first.id
    assert first.status == second.status == "sent"
    assert (first.evaluation_status, second.evaluation_status) == ("partial", "resolved")
    assert first.evidence["evaluation"]["next_action"] == "deepen"
    with pytest.raises(ValueError):
        repo.reserve_hint(
            db, dict(candidate(mid, "third"), round_number=3, parent_hint_id=second.id)
        )


def test_context_data(context, monkeypatch):
    db, mid = context
    data = dict(
        student_id="2",
        dimension="cognitive",
        timestamp="12",
        status="success",
        analysis={},
        evidence=[],
    )
    assert repo.get_meeting_state(db, mid) == "running"
    repo.save_cognitive(db, mid, "2", data)
    assert repo.get_cognitive(db, mid, "2") == [data]
    assert not repo.get_cognitive(db, mid, "3")
    monkeypatch.setattr(
        "app.services.gca_service.analyze_meeting_metrics",
        lambda *args: {"timeline": {"sliding_5min": [1, 2, 3]}},
    )
    assert repo.get_or_windows(db, mid) == [2, 3]
