"""evaluate_hint_candidates 的轻量集成测试（monkeypatch 掉 DB 查询）。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from app.services import hint_candidate_service as hcs
from gca_engine.engagement.hint_contracts import HintContext
from gca_engine.schemas import Utterance


def _gca(ors):
    return {
        "status": "success",
        "timeline": {
            "sliding_5min": [
                {
                    "center_second": (index + 1) * 30,
                    "group_metrics": {
                        "overall_responsivity": {
                            "mean": value,
                            "min": value,
                            "max": value,
                            "std": 0.0,
                            "count": 3,
                        }
                    },
                }
                for index, value in enumerate(ors)
            ]
        },
    }


def _make_context() -> tuple[HintContext, list[Utterance]]:
    utterances = [
        Utterance("117", "A", "我觉得……", 10.0, "a1"),
        Utterance("117", "A", "我认为……", 20.0, "a2"),
        Utterance("117", "A", "大概是这样", 30.0, "a3"),
    ]
    ctx = HintContext(
        meeting_id="117",
        meeting_status="running",
        now=70.0,
        online_students=[],
        utterances=[
            {
                "utterance_id": "a1",
                "student_id": "A",
                "text": "我觉得……",
                "timestamp": 10.0,
                "end_time": None,
                "relevance_score": 25,
                "relevance_status": "valid",
            },
            {
                "utterance_id": "a2",
                "student_id": "A",
                "text": "我认为……",
                "timestamp": 20.0,
                "end_time": None,
                "relevance_score": 30,
                "relevance_status": "valid",
            },
            {
                "utterance_id": "a3",
                "student_id": "A",
                "text": "大概是这样",
                "timestamp": 30.0,
                "end_time": None,
                "relevance_score": 15,
                "relevance_status": "valid",
            },
        ],
        gca_metrics=_gca([0.21, 0.18]),
        cognitive_results=[
            {
                "student_id": "A",
                "utterance_id": uid,
                "cognitive_types": ["opinion_expression"],
                "description": "表达观点",
                "status": "success",
            }
            for uid in ("a1", "a2", "a3")
        ],
        dimension_results=[
            {
                "meeting_id": "117",
                "student_id": "A",
                "dimensions": {
                    "cognitive": {
                        "dimension": "cognitive",
                        "student_id": "A",
                        "status": "success",
                        "evidence": [{"original_text": "我觉得……"}],
                    }
                },
            }
        ],
        hint_history=[],
    )
    return ctx, utterances


class TestEvaluateFiveScenarios(unittest.TestCase):
    def setUp(self):
        hcs.reset_hint_state(117)
        self.addCleanup(hcs.reset_hint_state, 117)
        self.ctx, self.utterances = _make_context()
        self.meeting = SimpleNamespace(status="running", started_at=None)
        patches = [
            mock.patch.object(
                hcs, "build_utterances", return_value=(self.meeting, self.utterances)
            ),
            mock.patch.object(hcs, "build_hint_context", return_value=self.ctx),
            mock.patch.object(hcs, "_active_cognitive_students", return_value=set()),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_three_new_scenarios_can_fire_together(self):
        result = hcs.evaluate_hint_candidates(117, object(), now_second=70.0)
        self.assertEqual(result["status"], "success")
        kinds = {item["hint_type"] for item in result["candidates"]}
        self.assertIn("off_topic", kinds)
        self.assertIn("no_interaction", kinds)
        self.assertIn("cognitive_deepening", kinds)
        self.assertEqual(result["candidate_count"], len(result["candidates"]))

    def test_candidates_carry_new_fields_and_multimodal_evidence(self):
        result = hcs.evaluate_hint_candidates(117, object(), now_second=70.0)
        for item in result["candidates"]:
            self.assertEqual(item["round_number"], 1)
            self.assertIsNone(item["parent_hint_id"])
            self.assertIsInstance(item["evidence_ids"], list)
        off_topic = next(i for i in result["candidates"] if i["hint_type"] == "off_topic")
        self.assertEqual(off_topic["evidence_ids"], ["a1", "a2", "a3"])
        # 已合入的 with_multimodal_evidence 把三维证据挂到 evidence.multimodal
        self.assertIn("multimodal", off_topic["evidence"])
        self.assertEqual(off_topic["evidence"]["scores"], [25, 30, 15])
        cognitive = next(i for i in result["candidates"] if i["hint_type"] == "cognitive_deepening")
        self.assertEqual(cognitive["evidence"]["cognitive_types"], ["opinion_expression"])

    def test_non_running_meeting_returns_not_running(self):
        self.meeting.status = "ended"
        result = hcs.evaluate_hint_candidates(117, object(), now_second=70.0)
        self.assertEqual(result["status"], "not_running")
        self.assertEqual(result["candidates"], [])


if __name__ == "__main__":
    unittest.main()
