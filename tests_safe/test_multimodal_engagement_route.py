"""三维投入（多模态）接口：鉴权、范围与参数校验。"""

from __future__ import annotations

import pytest


@pytest.fixture
def service_calls(monkeypatch):
    from app.services import multimodal_engagement_service as mes

    calls = {"student": [], "class": [], "options": []}

    def fake_student(db, meeting, user, window_seconds=60):
        calls["student"].append((meeting.id, user.id, window_seconds))
        return {
            "scope": "student",
            "meeting_id": meeting.id,
            "target": {"user_id": user.id, "username": user.username},
            "dimensions": {},
        }

    def fake_class(db, meeting, window_seconds=60):
        calls["class"].append((meeting.id, window_seconds))
        return {"scope": "class", "meeting_id": meeting.id, "target": None}

    def fake_options(db, meeting, window_seconds=60):
        calls["options"].append(window_seconds)
        return [{"user_id": 2, "username": "李同学"}]

    monkeypatch.setattr(mes, "analyze_student", fake_student)
    monkeypatch.setattr(mes, "analyze_class", fake_class)
    monkeypatch.setattr(mes, "student_options", fake_options)
    return calls


def test_multimodal_requires_session(client, seeded_ids):
    response = client.get(f"/api/engagement/{seeded_ids['meeting_id']}/multimodal")
    assert response.status_code == 401


def test_multimodal_unknown_meeting_is_404(client, teacher_headers):
    response = client.get("/api/engagement/999999/multimodal", headers=teacher_headers)
    assert response.status_code == 404


def test_teacher_class_scope_calls_analyze_class(
    client, seeded_ids, teacher_headers, service_calls
):
    response = client.get(
        f"/api/engagement/{seeded_ids['meeting_id']}/multimodal",
        params={"scope": "class", "window_seconds": 300},
        headers=teacher_headers,
    )
    assert response.status_code == 200
    assert response.json()["scope"] == "class"
    assert service_calls["class"] == [(seeded_ids["meeting_id"], 300)]


def test_teacher_student_scope_returns_options(client, seeded_ids, teacher_headers, service_calls):
    response = client.get(
        f"/api/engagement/{seeded_ids['meeting_id']}/multimodal",
        params={"username": "S2026001"},
        headers=teacher_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert service_calls["student"] == [(seeded_ids["meeting_id"], seeded_ids["student_id"], 60)]
    assert body["students"] == [{"user_id": 2, "username": "李同学"}]
    assert service_calls["options"] == [60]


def test_student_is_forced_to_self(client, seeded_ids, student_headers, service_calls):
    response = client.get(
        f"/api/engagement/{seeded_ids['meeting_id']}/multimodal",
        params={"username": "S2026002", "scope": "class"},
        headers=student_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "student"
    assert "students" not in body
    assert service_calls["class"] == []
    assert service_calls["student"] == [(seeded_ids["meeting_id"], seeded_ids["student_id"], 60)]


def test_invalid_window_seconds_is_rejected(client, seeded_ids, teacher_headers, service_calls):
    for value in (9, 601):
        response = client.get(
            f"/api/engagement/{seeded_ids['meeting_id']}/multimodal",
            params={"window_seconds": value},
            headers=teacher_headers,
        )
        assert response.status_code == 422


def test_invalid_scope_is_rejected(client, seeded_ids, teacher_headers, service_calls):
    response = client.get(
        f"/api/engagement/{seeded_ids['meeting_id']}/multimodal",
        params={"scope": "everyone"},
        headers=teacher_headers,
    )
    assert response.status_code == 422


def test_teacher_cannot_use_another_teachers_meeting(client, teacher_headers, service_calls):
    from app.core import database
    from app.models import Meeting, User

    db = database.SessionLocal()
    try:
        other = User(
            student_id="T-OTHER-MULTIMODAL",
            username="别的老师",
            password="not-a-real-hash",
            role="teacher",
        )
        db.add(other)
        db.commit()
        db.refresh(other)
        meeting = Meeting(
            class_code="OTHER-MULTIMODAL",
            teacher_id=other.id,
            topic="别人的课堂",
            status="ended",
            knowledge_points=[],
        )
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        meeting_id = meeting.id
    finally:
        db.close()

    try:
        response = client.get(
            f"/api/engagement/{meeting_id}/multimodal",
            headers=teacher_headers,
        )
        assert response.status_code == 403
        assert service_calls["student"] == []
    finally:
        db = database.SessionLocal()
        try:
            db.query(Meeting).filter(Meeting.id == meeting_id).delete()
            db.query(User).filter(User.student_id == "T-OTHER-MULTIMODAL").delete()
            db.commit()
        finally:
            db.close()
