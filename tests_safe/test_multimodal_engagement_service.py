"""三维投入（多模态）服务的纯逻辑：时间窗、指标整理与班级聚合。"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.services.multimodal_engagement_service import (
    DEFAULT_WINDOW_SECONDS,
    MAX_WINDOW_SECONDS,
    _aggregate,
    _mean_relevance,
    _present,
    _unique_join,
    resolve_window,
)


def test_resolve_window_clamps_to_bounds():
    end = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    meeting = SimpleNamespace(ended_at=end)

    start, got_end = resolve_window(meeting, 5)
    assert got_end == end
    assert (got_end - start).total_seconds() == 10

    start, _ = resolve_window(meeting, 9999)
    assert (end - start).total_seconds() == MAX_WINDOW_SECONDS

    start, _ = resolve_window(meeting, 0)
    assert (end - start).total_seconds() == DEFAULT_WINDOW_SECONDS


def test_mean_relevance_ignores_missing_and_out_of_range():
    rows = [
        SimpleNamespace(relevance_score=80),
        SimpleNamespace(relevance_score=None),
        SimpleNamespace(relevance_score=120),
        SimpleNamespace(relevance_score=-5),
        SimpleNamespace(relevance_score=90),
    ]
    assert _mean_relevance(rows) == 85.0
    assert _mean_relevance([SimpleNamespace(relevance_score=None)]) is None


def test_unique_join_dedupes_and_strips():
    assert _unique_join([" 发言积极 ", "发言积极", "", None, "互动良好"]) == "发言积极；互动良好"
    assert _unique_join([]) == ""


def test_present_behavioral_uses_speech_stats():
    stats = {"speech_count": 3, "speech_ratio": 0.25}
    got = _present("behavioral", {"status": "success", "analysis": {}, "evidence": []}, stats)
    assert got["status"] == "success"
    assert {"label": "发言次数", "value": "3"} in got["metrics"]
    assert {"label": "发言占比", "value": "25.0%"} in got["metrics"]


def test_present_emotional_falls_back_when_no_input():
    got = _present("emotional", {"status": "no_input"}, {})
    assert got["status"] == "no_input"
    assert got["metrics"] == [{"label": "情绪标签", "value": "—"}]
    assert got["summary"] == ""


def test_present_cognitive_shows_relevance_or_dash():
    got = _present(
        "cognitive",
        {"status": "success", "analysis": {"description": "相关度描述"}},
        {"avg_relevance": 80.0},
    )
    assert got["summary"] == "相关度描述"
    assert {"label": "平均相关度", "value": "80.0"} in got["metrics"]

    empty = _present("cognitive", {"status": "no_input"}, {"avg_relevance": None})
    assert {"label": "平均相关度", "value": "—"} in empty["metrics"]


def _student(username, dimensions):
    return {"target": {"username": username}, "dimensions": dimensions}


def test_aggregate_behavioral_success_keeps_every_student():
    results = [
        _student(
            "李同学", {"behavioral": {"status": "success", "summary": "发言积极", "evidence": []}}
        ),
        _student(
            "王同学", {"behavioral": {"status": "success", "summary": "发言积极", "evidence": []}}
        ),
    ]
    got = _aggregate("behavioral", results, {"speech_count": 5, "speaker_count": 2})
    assert got["status"] == "success"
    assert {"label": "发言总次数", "value": "5"} in got["metrics"]
    assert {"label": "参与人数", "value": "2"} in got["metrics"]
    assert "李同学：发言积极" in got["summary"]
    assert "王同学：发言积极" in got["summary"]


def test_aggregate_emotional_counts_dominant_labels():
    def emotional(label):
        return {
            "status": "success",
            "summary": "",
            "analysis": {"emotion_label": label},
            "evidence": [],
        }

    results = [
        _student("a", {"emotional": emotional("positive")}),
        _student("b", {"emotional": emotional("positive")}),
        _student("c", {"emotional": emotional("negative")}),
    ]
    got = _aggregate("emotional", results, {})
    assert got["status"] == "success"
    assert got["analysis"]["emotion_distribution"] == {"positive": 2, "negative": 1}


def test_aggregate_status_priority_error_over_no_input():
    no_input = [
        _student("a", {"behavioral": {"status": "no_input", "summary": "", "evidence": []}})
    ]
    assert _aggregate("behavioral", no_input, {})["status"] == "no_input"

    errored = [_student("a", {"behavioral": {"status": "error", "summary": "", "evidence": []}})]
    assert _aggregate("behavioral", errored, {})["status"] == "error"
