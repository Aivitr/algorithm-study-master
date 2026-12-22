"""生成侧契约测试：用真实 HintCandidate + 真实 HintContext 跑 generate_hint。

证明成员二的 generate_hint 能直接吃岳柔产出的真实对象（dataclass），产出严格
HintOutput，而不只是吃测试里手搓的 dict/SimpleNamespace。覆盖 compute_hint_candidates
能产出的四类可生成场景：discussion_stall / low_participation / no_interaction /
cognitive_deepening。off_topic 因真实 HintContext 尚无 discussion_topic 字段，
生成侧会被 insufficient_evidence 卡住，单独断言（触发侧仍能出候选）。
"""

import json
from unittest.mock import Mock

import pytest

from app.services.hint_generator import generate_hint
from gca_engine.engagement.hint_contracts import HintContext
from gca_engine.engagement.multimodal.client import ModelClient, ModelError
from gca_engine.engagement.multimodal.protocols import HintOutput
from gca_engine.engagement.triggers import compute_hint_candidates
from gca_engine.schemas import Utterance

MEETING = "mock-1"

# 30～80 字、不含姓名/编号/阈值/回应度/相关度评分/浅层认知/参与不足、单个问号以内的安全引导语。
CONTENT = "请结合刚才讨论里的具体观点，用自己的话补充一个能支持该观点的例子，并说明理由。"


def _utt(uid, sid, text, ts):
    return Utterance(
        meeting_id=MEETING, speaker_id=sid, text=text, timestamp=float(ts), utterance_id=uid
    )


def _udict(u):
    return {
        "utterance_id": u.utterance_id,
        "student_id": u.speaker_id,
        "text": u.text,
        "timestamp": u.timestamp,
        "end_time": u.end_time,
        "relevance_score": None,
        "relevance_status": "missing",
    }


def _client(candidate):
    """假客户端：回显 user 里的 trigger_reason，保证 generated 校验通过。"""
    client = Mock(spec=ModelClient)

    def _complete(system, user, required_fields=None):
        return {
            "status": "generated",
            "trigger_reason": json.loads(user)["trigger_reason"],
            "target": candidate.target_type,
            "hint_content": CONTENT,
            "evidence": ["有原文支持"],
            "priority": "medium",
        }

    client.complete_json.side_effect = _complete
    return client


def _candidates(utterances, *, now, **kwargs):
    return compute_hint_candidates(MEETING, utterances, now_second=now, **kwargs)


def _assert_generated(candidate, ctx):
    out = generate_hint(candidate, ctx, client=_client(candidate))
    assert isinstance(out, HintOutput)
    assert out.status == "generated"
    assert out.target == candidate.target_type
    assert out.trigger_reason == [candidate.trigger_reason]
    return out


# ── 1. 讨论停滞（小组级 · 已有）──
def test_discussion_stall_contract():
    utterances = [_utt("t1", "A", "先说观点", 10.0), _utt("t2", "B", "我补充一下", 100.0)]
    now = 230.0
    ctx = HintContext(
        meeting_id=MEETING,
        meeting_status="running",
        now=now,
        utterances=[_udict(u) for u in utterances],
    )
    candidates = _candidates(utterances, now=now)
    stall = [c for c in candidates if c.hint_type == "discussion_stall"]
    assert len(stall) == 1
    _assert_generated(stall[0], ctx)


# ── 2. 参与不足（学生级 · 已有）──
def test_low_participation_contract():
    utterances = [
        _utt("t1", "A", "……", 10.0),
        _utt("t2", "A", "……", 300.0),
        _utt("t3", "B", "……", 400.0),
        _utt("t4", "B", "……", 500.0),
        _utt("t5", "C", "……", 450.0),
        _utt("t6", "C", "……", 600.0),
    ]
    now = 660.0
    ctx = HintContext(
        meeting_id=MEETING,
        meeting_status="running",
        now=now,
        utterances=[_udict(u) for u in utterances],
    )
    candidates = _candidates(utterances, now=now)
    low = [c for c in candidates if c.hint_type == "low_participation"]
    assert [c.target_user_id for c in low] == ["A"]
    _assert_generated(low[0], ctx)


# ── 3. 缺少相互回应（小组级 · 新增）──
def test_no_interaction_contract():
    utterances = [_utt("n1", "A", "我的观点", 10.0), _utt("n2", "B", "回应一下", 20.0)]
    gca_metrics = {
        "status": "success",
        "timeline": {
            "sliding_5min": [
                {"center_second": 30, "group_metrics": {"overall_responsivity": {"mean": 0.21}}},
                {"center_second": 60, "group_metrics": {"overall_responsivity": {"mean": 0.18}}},
            ]
        },
    }
    now = 60.0
    ctx = HintContext(
        meeting_id=MEETING,
        meeting_status="running",
        now=now,
        utterances=[_udict(u) for u in utterances],
        gca_metrics=gca_metrics,
    )
    candidates = _candidates(utterances, now=now, gca_metrics=gca_metrics)
    noi = [c for c in candidates if c.hint_type == "no_interaction"]
    assert len(noi) == 1
    _assert_generated(noi[0], ctx)


# ── 4. 个人认知深化（学生级 · 新增）：顺带用真实 cognitive_results 结构过 collect_cognitive ──
def test_cognitive_deepening_contract():
    utterances = [
        _utt("a1", "A", "这是我的看法", 10.0),
        _utt("a2", "A", "我再补充一点", 20.0),
        _utt("a3", "A", "总之这样更好", 30.0),
    ]
    cognitive_labels = {u.utterance_id: ["opinion_expression"] for u in utterances}
    # 岳柔预匹配的真实结构：student_id / utterance_id / cognitive_types / description / status，
    # 没有 evidence 键（collect_cognitive 里 _get(r,"evidence",True) 靠默认值兜住）。
    cognitive_results = [
        {
            "student_id": "A",
            "utterance_id": u.utterance_id,
            "cognitive_types": ["opinion_expression"],
            "description": "表达观点",
            "status": "success",
        }
        for u in utterances
    ]
    now = 40.0
    ctx = HintContext(
        meeting_id=MEETING,
        meeting_status="running",
        now=now,
        utterances=[_udict(u) for u in utterances],
        cognitive_results=cognitive_results,
    )
    candidates = _candidates(utterances, now=now, cognitive_labels=cognitive_labels)
    cd = [c for c in candidates if c.hint_type == "cognitive_deepening"]
    assert len(cd) == 1
    assert cd[0].target_user_id == "A"
    assert cd[0].evidence_ids == ["a1", "a2", "a3"]
    _assert_generated(cd[0], ctx)


# ── 5. off_topic：规则侧能触发，但生成侧被真实 HintContext 缺 discussion_topic 卡住 ──
def test_off_topic_generation_blocked_without_discussion_topic():
    utterances = [
        _utt("o1", "A", "聊点别的", 10.0),
        _utt("o2", "B", "最近天气不错", 20.0),
        _utt("o3", "A", "中午吃什么", 30.0),
    ]
    relevance_scores = {"o1": 25, "o2": 30, "o3": 15}
    now = 40.0
    ctx = HintContext(
        meeting_id=MEETING,
        meeting_status="running",
        now=now,
        utterances=[_udict(u) for u in utterances],
    )
    candidates = _candidates(utterances, now=now, relevance_scores=relevance_scores)
    off = [c for c in candidates if c.hint_type == "off_topic"]
    assert len(off) == 1  # 触发侧正常产出候选
    with pytest.raises(ModelError, match="insufficient_evidence"):
        generate_hint(off[0], ctx, client=_client(off[0]))
