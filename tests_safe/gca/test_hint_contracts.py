"""HintContext / HintEvaluation 结构测试（成员一 · 岳柔）。"""

import unittest

from gca_engine.engagement.hint_contracts import (
    EVALUATION_STATUSES,
    NEXT_ACTIONS,
    RELEVANCE_STATUSES,
    HintContext,
    HintEvaluation,
)


class TestHintContext(unittest.TestCase):
    def test_minimal_context(self):
        ctx = HintContext(meeting_id="117", meeting_status="running", now=120.0)
        self.assertEqual(ctx.meeting_id, "117")
        self.assertEqual(ctx.discussion_topic, "")
        self.assertEqual(ctx.stage, "讨论中")
        self.assertEqual(ctx.online_students, [])
        self.assertEqual(ctx.utterances, [])
        self.assertEqual(ctx.gca_metrics, {})
        self.assertEqual(ctx.cognitive_results, [])
        self.assertEqual(ctx.dimension_results, [])
        self.assertEqual(ctx.hint_history, [])
        data = ctx.to_dict()
        self.assertEqual(data["now"], 120.0)

    def test_all_fields_roundtrip(self):
        ctx = HintContext(
            meeting_id="117",
            meeting_status="running",
            now=120.0,
            discussion_topic="光合作用与呼吸作用",
            stage="小组讨论",
            online_students=["52", "53"],
            utterances=[
                {
                    "utterance_id": "201",
                    "student_id": "52",
                    "text": "我认为……",
                    "timestamp": 10.0,
                    "end_time": None,
                    "relevance_score": 35,
                    "relevance_status": "valid",
                }
            ],
            gca_metrics={"status": "success"},
            cognitive_results=[
                {
                    "student_id": "52",
                    "utterance_id": "201",
                    "cognitive_types": ["opinion_expression"],
                    "description": "表达观点",
                    "status": "success",
                }
            ],
            dimension_results=[{"student_id": "52", "dimensions": {}}],
            hint_history=[{"id": 1, "status": "candidate"}],
        )
        data = ctx.to_dict()
        self.assertEqual(data["online_students"], ["52", "53"])
        self.assertEqual(data["discussion_topic"], "光合作用与呼吸作用")
        self.assertEqual(data["stage"], "小组讨论")
        self.assertEqual(data["utterances"][0]["relevance_status"], "valid")
        self.assertEqual(data["cognitive_results"][0]["cognitive_types"], ["opinion_expression"])
        self.assertEqual(len(data["dimension_results"]), 1)

    def test_empty_meeting_id_raises(self):
        with self.assertRaises(ValueError):
            HintContext(meeting_id="", meeting_status="running", now=1.0)

    def test_negative_now_raises(self):
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=-1.0)

    def test_bool_now_raises(self):
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=True)

    def test_wrong_container_types_raise(self):
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=1.0, utterances="x")
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=1.0, gca_metrics=[])

    def test_topic_stage_must_be_str(self):
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=1.0, discussion_topic=1)
        with self.assertRaises(ValueError):
            HintContext(meeting_id="m1", meeting_status="running", now=1.0, stage=None)

    def test_enum_constants(self):
        self.assertEqual(RELEVANCE_STATUSES, ("valid", "missing", "invalid"))
        self.assertEqual(len(EVALUATION_STATUSES), 5)
        self.assertEqual(NEXT_ACTIONS, ("end", "deepen", "retry_easier", "stop"))


class TestHintEvaluation(unittest.TestCase):
    def _eval(self, **kwargs):
        base = dict(
            hint_id=301,
            round_number=1,
            evaluation_status="partial",
            evaluation_reason="学生补充了原因，但尚未解释具体机制",
            evidence_ids=["215", "218", "221"],
            next_action="deepen",
        )
        base.update(kwargs)
        return HintEvaluation(**base)

    def test_valid_roundtrip(self):
        data = self._eval().to_dict()
        self.assertEqual(data["evaluation_status"], "partial")
        self.assertEqual(data["next_action"], "deepen")
        self.assertEqual(data["evidence_ids"], ["215", "218", "221"])

    def test_defaults(self):
        evaluation = HintEvaluation(
            hint_id=1, round_number=2, evaluation_status="resolved", evaluation_reason="ok"
        )
        self.assertEqual(evaluation.evidence_ids, [])
        self.assertEqual(evaluation.next_action, "end")

    def test_bad_status_raises(self):
        with self.assertRaises(ValueError):
            self._eval(evaluation_status="unknown")

    def test_bad_next_action_raises(self):
        with self.assertRaises(ValueError):
            self._eval(next_action="continue")

    def test_bad_round_number_raises(self):
        for bad in (0, 3, "1", True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self._eval(round_number=bad)

    def test_bad_hint_id_raises(self):
        with self.assertRaises(ValueError):
            self._eval(hint_id=0)

    def test_bad_evidence_ids_raises(self):
        with self.assertRaises(ValueError):
            self._eval(evidence_ids=[1])


if __name__ == "__main__":
    unittest.main()
