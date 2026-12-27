"""下一阶段新增三类规则 + 五场景编排的测试（成员一 · 岳柔）。"""

import unittest

from gca_engine.engagement.protocols import HintCandidate
from gca_engine.engagement.triggers import (
    HintTriggerConfig,
    HintTriggerState,
    cognitive_deepening_candidates,
    compute_hint_candidates,
    no_interaction_candidates,
    off_topic_candidates,
)
from gca_engine.schemas import Utterance


def _u(speaker: str, ts: float, uid: str | None = None) -> Utterance:
    return Utterance(
        meeting_id="m1",
        speaker_id=speaker,
        text=f"{speaker} 的发言",
        timestamp=ts,
        utterance_id=uid or f"t-{speaker}-{ts}",
    )


def _gca(ors: list[float], status: str = "success") -> dict:
    windows = [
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
    return {"status": status, "timeline": {"sliding_5min": windows}}


class TestOffTopic(unittest.TestCase):
    def _scene(self):
        return [_u("A", 10.0, "t1"), _u("B", 20.0, "t2"), _u("A", 30.0, "t3")]

    def test_triggers_when_last_three_below_threshold(self):
        candidates = off_topic_candidates(
            "m1", self._scene(), relevance_scores={"t1": 25, "t2": 30, "t3": 15}, now_second=40.0
        )
        self.assertEqual(len(candidates), 1)
        c = candidates[0]
        self.assertIsInstance(c, HintCandidate)
        self.assertEqual(c.hint_type, "off_topic")
        self.assertEqual(c.target_type, "group")
        self.assertIsNone(c.target_user_id)
        self.assertEqual(c.evidence["scores"], [25, 30, 15])
        self.assertEqual(c.evidence["threshold"], 40)
        self.assertEqual(c.evidence_ids, ["t1", "t2", "t3"])
        self.assertEqual(c.trigger_reason, "连续 3 条发言相关度低于 40 分")
        self.assertEqual(c.dedupe_key, "off_topic:m1:group:t3")
        self.assertEqual(c.round_number, 1)
        self.assertIsNone(c.parent_hint_id)

    def test_threshold_is_strict(self):
        # 40 分不算「低于 40」
        candidates = off_topic_candidates(
            "m1", self._scene(), relevance_scores={"t1": 25, "t2": 30, "t3": 40}, now_second=40.0
        )
        self.assertEqual(candidates, [])

    def test_missing_score_no_trigger(self):
        # 一条没评分 → 数据不足，不把「没评上」当低分
        candidates = off_topic_candidates(
            "m1", self._scene(), relevance_scores={"t1": 25, "t3": 15}, now_second=40.0
        )
        self.assertEqual(candidates, [])

    def test_only_last_three_count(self):
        us = [_u("A", 5.0, "t0")] + self._scene()
        ok = off_topic_candidates(
            "m1",
            us,
            relevance_scores={"t0": 60, "t1": 25, "t2": 30, "t3": 15},
            now_second=40.0,
        )
        self.assertEqual(len(ok), 1)
        # 最后三条里有一条高分就不算
        bad = off_topic_candidates(
            "m1",
            self._scene() + [_u("B", 35.0, "t4")],
            relevance_scores={"t1": 25, "t2": 30, "t3": 15, "t4": 50},
            now_second=40.0,
        )
        self.assertEqual(bad, [])

    def test_needs_three_scored_utterances(self):
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2")]
        self.assertEqual(
            off_topic_candidates("m1", us, relevance_scores={"t1": 10, "t2": 20}, now_second=30.0),
            [],
        )

    def test_old_utterances_outside_window_ignored(self):
        candidates = off_topic_candidates(
            "m1",
            self._scene(),
            relevance_scores={"t1": 25, "t2": 30, "t3": 15},
            now_second=400.0,
        )
        self.assertEqual(candidates, [])

    def test_no_scores_no_trigger(self):
        self.assertEqual(off_topic_candidates("m1", self._scene(), now_second=40.0), [])

    def test_custom_config(self):
        config = HintTriggerConfig(off_topic_consecutive=2, off_topic_relevance_threshold=50)
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2")]
        candidates = off_topic_candidates(
            "m1", us, relevance_scores={"t1": 45, "t2": 30}, now_second=30.0, config=config
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].evidence["scores"], [45, 30])


class TestNoInteraction(unittest.TestCase):
    def test_triggers_when_last_two_windows_below_threshold(self):
        candidates = no_interaction_candidates(
            "m1", gca_metrics=_gca([0.21, 0.18]), now_second=60.0
        )
        self.assertEqual(len(candidates), 1)
        c = candidates[0]
        self.assertEqual(c.hint_type, "no_interaction")
        self.assertEqual(c.target_type, "group")
        self.assertIsNone(c.target_user_id)
        self.assertAlmostEqual(c.evidence["group_responsivity"], 0.18)
        self.assertAlmostEqual(c.evidence["previous_or"], 0.21)
        self.assertAlmostEqual(c.evidence["threshold"], 0.30)
        self.assertEqual(c.evidence["consecutive_points"], 2)
        self.assertEqual(c.dedupe_key, "no_interaction:m1:group:60")
        self.assertIn("0.18", c.trigger_reason)

    def test_previous_window_above_threshold(self):
        self.assertEqual(
            no_interaction_candidates("m1", gca_metrics=_gca([0.31, 0.18]), now_second=60.0),
            [],
        )

    def test_threshold_is_strict(self):
        self.assertEqual(
            no_interaction_candidates("m1", gca_metrics=_gca([0.30, 0.18]), now_second=60.0),
            [],
        )

    def test_only_last_two_windows(self):
        candidates = no_interaction_candidates(
            "m1", gca_metrics=_gca([0.9, 0.2, 0.1]), now_second=90.0
        )
        self.assertEqual(len(candidates), 1)
        self.assertAlmostEqual(candidates[0].evidence["previous_or"], 0.2)

    def test_one_window_insufficient(self):
        self.assertEqual(
            no_interaction_candidates("m1", gca_metrics=_gca([0.1]), now_second=30.0), []
        )

    def test_status_not_success_no_trigger(self):
        self.assertEqual(
            no_interaction_candidates(
                "m1", gca_metrics=_gca([0.1, 0.1], status="empty_transcript"), now_second=60.0
            ),
            [],
        )

    def test_missing_metrics_no_trigger(self):
        self.assertEqual(no_interaction_candidates("m1", now_second=60.0), [])
        self.assertEqual(
            no_interaction_candidates("m1", gca_metrics={"status": "failure"}, now_second=60.0),
            [],
        )
        broken = {"status": "success", "timeline": {"sliding_5min": [{}, {}]}}
        self.assertEqual(no_interaction_candidates("m1", gca_metrics=broken, now_second=60.0), [])

    def test_custom_threshold(self):
        config = HintTriggerConfig(no_interaction_or_threshold=0.1)
        self.assertEqual(
            no_interaction_candidates(
                "m1", gca_metrics=_gca([0.2, 0.18]), now_second=60.0, config=config
            ),
            [],
        )

    def test_bad_meeting_id_raises(self):
        with self.assertRaises(ValueError):
            no_interaction_candidates("", gca_metrics=_gca([0.1, 0.1]), now_second=60.0)


class TestCognitiveDeepening(unittest.TestCase):
    def _scene(self):
        return [_u("A", 10.0, "a1"), _u("A", 20.0, "a2"), _u("A", 30.0, "a3")]

    def _all(self, label="opinion_expression"):
        return {"a1": [label], "a2": [label], "a3": [label]}

    def test_triggers_for_shallow_run(self):
        candidates = cognitive_deepening_candidates(
            "m1", self._scene(), cognitive_labels=self._all(), now_second=40.0
        )
        self.assertEqual(len(candidates), 1)
        c = candidates[0]
        self.assertEqual(c.hint_type, "cognitive_deepening")
        self.assertEqual(c.target_type, "student")
        self.assertEqual(c.target_user_id, "A")
        self.assertEqual(c.evidence["cognitive_types"], ["opinion_expression"])
        self.assertEqual(c.evidence["shallow_ratio"], 1.0)
        self.assertEqual(c.evidence["utterance_count"], 3)
        self.assertEqual(c.evidence_ids, ["a1", "a2", "a3"])
        self.assertEqual(c.dedupe_key, "cognitive_deepening:m1:student:A")
        self.assertEqual(c.round_number, 1)

    def test_deep_label_breaks_run(self):
        labels = {
            "a1": ["opinion_expression"],
            "a2": ["analytical_reasoning"],
            "a3": ["opinion_expression"],
        }
        self.assertEqual(
            cognitive_deepening_candidates(
                "m1", self._scene(), cognitive_labels=labels, now_second=40.0
            ),
            [],
        )

    def test_missing_labels_break_chain(self):
        labels = {
            "a1": ["opinion_expression"],
            "a2": None,
            "a3": ["opinion_expression"],
            "a4": ["opinion_expression"],
        }
        us = self._scene() + [_u("A", 40.0, "a4")]
        # 有效链只有最后 2 条 → 不足 3，不触发
        self.assertEqual(
            cognitive_deepening_candidates("m1", us, cognitive_labels=labels, now_second=50.0),
            [],
        )

    def test_empty_labels_treated_as_missing(self):
        labels = {"a1": [], "a2": ["opinion_expression"], "a3": ["opinion_expression"]}
        self.assertEqual(
            cognitive_deepening_candidates(
                "m1", self._scene(), cognitive_labels=labels, now_second=40.0
            ),
            [],
        )

    def test_multiple_students(self):
        us = self._scene() + [_u("B", 12.0, "b1"), _u("B", 22.0, "b2"), _u("B", 32.0, "b3")]
        labels = {
            "a1": ["opinion_expression"],
            "a2": ["opinion_expression"],
            "a3": ["opinion_expression"],
            "b1": ["opinion_expression"],
            "b2": ["questioning"],
            "b3": ["elaboration"],
        }
        candidates = cognitive_deepening_candidates(
            "m1", us, cognitive_labels=labels, now_second=50.0
        )
        # A 连 3 条都是浅层 → 触发；B 有一条 elaboration → 不触发
        self.assertEqual([c.target_user_id for c in candidates], ["A"])
        self.assertEqual(candidates[0].evidence["cognitive_types"], ["opinion_expression"])

    def test_insufficient_utterances(self):
        us = [_u("A", 10.0, "a1"), _u("A", 20.0, "a2")]
        labels = {"a1": ["opinion_expression"], "a2": ["opinion_expression"]}
        self.assertEqual(
            cognitive_deepening_candidates("m1", us, cognitive_labels=labels, now_second=30.0),
            [],
        )

    def test_no_labels_input_no_trigger(self):
        self.assertEqual(cognitive_deepening_candidates("m1", self._scene(), now_second=40.0), [])

    def test_custom_config(self):
        config = HintTriggerConfig(cognitive_deepening_consecutive=2)
        us = [_u("A", 10.0, "a1"), _u("A", 20.0, "a2")]
        labels = {"a1": ["opinion_expression"], "a2": ["opinion_expression"]}
        candidates = cognitive_deepening_candidates(
            "m1", us, cognitive_labels=labels, now_second=30.0, config=config
        )
        self.assertEqual(len(candidates), 1)


class TestComputeFiveScenarios(unittest.TestCase):
    """compute_hint_candidates 接入新数据后能产出新场景；没数据就跳过。"""

    def test_off_topic_enabled_only_with_scores(self):
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2"), _u("C", 30.0, "t3")]
        scores = {"t1": 25, "t2": 30, "t3": 15}
        with_scores = compute_hint_candidates("m1", us, now_second=70.0, relevance_scores=scores)
        self.assertIn("off_topic", {c.hint_type for c in with_scores})
        without = compute_hint_candidates("m1", us, now_second=70.0)
        self.assertNotIn("off_topic", {c.hint_type for c in without})

    def test_no_interaction_enabled_with_gca(self):
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2"), _u("C", 30.0, "t3")]
        got = compute_hint_candidates("m1", us, now_second=70.0, gca_metrics=_gca([0.21, 0.18]))
        self.assertIn("no_interaction", {c.hint_type for c in got})

    def test_cognitive_deepening_enabled_with_labels(self):
        us = [_u("A", 10.0, "a1"), _u("A", 20.0, "a2"), _u("A", 30.0, "a3")]
        labels = {
            "a1": ["opinion_expression"],
            "a2": ["opinion_expression"],
            "a3": ["opinion_expression"],
        }
        got = compute_hint_candidates("m1", us, now_second=70.0, cognitive_labels=labels)
        self.assertIn("cognitive_deepening", {c.hint_type for c in got})

    def test_new_candidates_respect_cooldown(self):
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2"), _u("C", 30.0, "t3")]
        scores = {"t1": 25, "t2": 30, "t3": 15}
        state = HintTriggerState()
        first = compute_hint_candidates(
            "m1", us, now_second=70.0, relevance_scores=scores, state=state
        )
        self.assertTrue(any(c.hint_type == "off_topic" for c in first))
        second = compute_hint_candidates(
            "m1", us, now_second=70.0, relevance_scores=scores, state=state
        )
        self.assertEqual([c for c in second if c.hint_type == "off_topic"], [])

    def test_missing_one_kind_does_not_block_others(self):
        us = [_u("A", 10.0, "t1"), _u("B", 20.0, "t2"), _u("C", 30.0, "t3")]
        scores = {"t1": 25, "t2": 30, "t3": 15}
        got = compute_hint_candidates(
            "m1", us, now_second=70.0, relevance_scores=scores, gca_metrics={}
        )
        self.assertIn("off_topic", {c.hint_type for c in got})
        self.assertNotIn("no_interaction", {c.hint_type for c in got})


if __name__ == "__main__":
    unittest.main()
