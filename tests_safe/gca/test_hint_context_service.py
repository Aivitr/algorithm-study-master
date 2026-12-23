"""build_hint_context 的轻量单测：fake DB + monkeypatch，不需要真数据库。

（app 层模块需要 sqlalchemy 等依赖；在完整环境跑 pytest 即可。）
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from app.services import hint_context_service as svc
from gca_engine.schemas import Utterance


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def limit(self, _n):
        return self

    def all(self):
        return list(self._rows)


class _FakeDB:
    def __init__(self, transcripts=(), hints=()):
        self._transcripts = transcripts
        self._hints = hints

    def query(self, model):
        name = getattr(model, "__name__", "")
        if name == "Transcript":
            return _FakeQuery(self._transcripts)
        if name == "HintLog":
            return _FakeQuery(self._hints)
        raise AssertionError(f"unexpected query: {name}")


def _utterance(uid: str, text: str, ts: float) -> Utterance:
    return Utterance(meeting_id="117", speaker_id="52", text=text, timestamp=ts, utterance_id=uid)


def _cognitive_dimension(original_text: str) -> dict:
    return {
        "meeting_id": "117",
        "student_id": "52",
        "timestamp": "2026-12-22T10:00:00+08:00",
        "dimensions": {
            "cognitive": {
                "dimension": "cognitive",
                "student_id": "52",
                "timestamp": "2026-12-22T10:00:00+08:00",
                "status": "success",
                "analysis": {"cognitive_types": ["opinion_expression"], "description": "表达观点"},
                "evidence": [
                    {
                        "original_text": original_text,
                        "cognitive_type": "opinion_expression",
                        "description": "表达看法",
                    }
                ],
            }
        },
    }


class TestBuildHintContext(unittest.TestCase):
    def setUp(self):
        self.meeting = SimpleNamespace(status="running", started_at=None, topic="光合作用讨论")
        self.utterances = [
            _utterance("201", "这是一个观点", 10.0),
            _utterance("202", "补充一下", 20.0),
        ]
        self.transcripts = [
            SimpleNamespace(id=201, relevance_score=0),
            SimpleNamespace(id=202, relevance_score=35),
        ]
        self.patches = [
            mock.patch.object(
                svc, "build_utterances", return_value=(self.meeting, self.utterances)
            ),
            mock.patch.object(svc, "analyze_meeting_metrics", return_value={"status": "success"}),
            mock.patch.object(svc, "online_member_ids", return_value=["52"]),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_context_fields(self):
        db = _FakeDB(transcripts=self.transcripts)
        ctx = svc.build_hint_context(db, 117, 120.0)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.meeting_id, "117")
        self.assertEqual(ctx.meeting_status, "running")
        self.assertEqual(ctx.now, 120.0)
        self.assertEqual(ctx.discussion_topic, "光合作用讨论")
        self.assertEqual(ctx.stage, "讨论中")
        self.assertEqual(ctx.online_students, ["52"])
        self.assertEqual(ctx.gca_metrics, {"status": "success"})
        self.assertEqual(len(ctx.utterances), 2)
        # relevance_score 0 且没有 relevance_status 列 → missing（0 不能冒充有效评分）
        self.assertEqual(ctx.utterances[0]["relevance_score"], 0)
        self.assertEqual(ctx.utterances[0]["relevance_status"], "missing")
        self.assertEqual(ctx.utterances[1]["relevance_status"], "valid")
        self.assertEqual(ctx.hint_history, [])
        self.assertEqual(ctx.dimension_results, [])
        self.assertEqual(ctx.cognitive_results, [])

    def test_stage_present_is_used_and_empty_topic_is_blank(self):
        self.meeting.stage = "小组汇报"
        self.meeting.topic = None
        ctx = svc.build_hint_context(_FakeDB(transcripts=self.transcripts), 117, 120.0)
        self.assertEqual(ctx.stage, "小组汇报")
        self.assertEqual(ctx.discussion_topic, "")

    def test_now_defaults_to_last_utterance_without_started_at(self):
        ctx = svc.build_hint_context(_FakeDB(transcripts=self.transcripts), 117)
        self.assertEqual(ctx.now, 20.0)

    def test_cognitive_results_matched_by_original_text(self):
        results = [_cognitive_dimension("这是一个观点")]
        ctx = svc.build_hint_context(
            _FakeDB(transcripts=self.transcripts), 117, 120.0, dimension_results=results
        )
        self.assertEqual(len(ctx.cognitive_results), 1)
        item = ctx.cognitive_results[0]
        self.assertEqual(item["student_id"], "52")
        self.assertEqual(item["utterance_id"], "201")
        self.assertEqual(item["cognitive_types"], ["opinion_expression"])
        self.assertEqual(item["status"], "success")
        self.assertEqual(ctx.dimension_results, results)

    def test_cognitive_evidence_not_matching_is_dropped(self):
        results = [_cognitive_dimension("不存在的原文")]
        ctx = svc.build_hint_context(
            _FakeDB(transcripts=self.transcripts), 117, 120.0, dimension_results=results
        )
        self.assertEqual(ctx.cognitive_results, [])

    def test_missing_meeting_returns_none(self):
        with mock.patch.object(svc, "build_utterances", return_value=(None, [])):
            self.assertIsNone(svc.build_hint_context(_FakeDB(), 999, 1.0))


class TestRelevanceStatus(unittest.TestCase):
    def test_explicit_status_wins(self):
        row = SimpleNamespace(relevance_score=0, relevance_status="valid")
        self.assertEqual(svc._relevance_status(row), "valid")
        row = SimpleNamespace(relevance_score=80, relevance_status="missing")
        self.assertEqual(svc._relevance_status(row), "missing")

    def test_legacy_fallback_without_column(self):
        self.assertEqual(svc._relevance_status(SimpleNamespace(relevance_score=0)), "missing")
        self.assertEqual(svc._relevance_status(SimpleNamespace(relevance_score=35)), "valid")
        self.assertEqual(svc._relevance_status(SimpleNamespace(relevance_score=None)), "missing")


if __name__ == "__main__":
    unittest.main()
