"""只使用假客户端。公共契约落地前，模拟字段仅存在于测试。"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import hint_generator as gen
from app.services.hint_evaluation import _assess_responses, _followup
from gca_engine.engagement.multimodal.client import ModelClient, ModelError
from gca_engine.engagement.multimodal.hint_context import with_multimodal_evidence
from gca_engine.engagement.multimodal.protocols import (
    HINT_INPUT_FIELDS,
    HintOutput,
    validate_hint_input_fields,
)


@pytest.fixture
def ctx():
    def result(sid):
        return dict(
            meeting_id="7",
            student_id=sid,
            dimensions={
                "emotional": dict(
                    student_id=sid,
                    dimension="emotional",
                    timestamp="2026-12-01T10:00:00Z",
                    status="success",
                    analysis=dict(emotion_label="interest", description="关注话题"),
                    evidence=["面向屏幕"],
                )
            },
        )

    return SimpleNamespace(
        meeting_id="7",
        round_id=3,
        discussion_topic="调度算法",
        teaching_goal="禁止传递",
        utterances=[
            dict(student_id="52", name="李明", text="轮转更公平", timestamp=2, utterance_id="2"),
            dict(student_id="peer-99", text="李明提到了公平", timestamp=1, utterance_id="1"),
            dict(
                student_id="teacher", text="教师原话", role="teacher", timestamp=3, utterance_id="3"
            ),
            dict(student_id="52", text="旧轮", round_id=2, timestamp=0, utterance_id="4"),
            dict(student_id="52", text="别班", meeting_id="8", timestamp=0, utterance_id="5"),
        ],
        cognitive_results=[
            dict(
                student_id="52",
                utterance_id="2",
                status="success",
                cognitive_types=["opinion_expression"],
            )
        ],
        dimension_results=[
            result("52"),
            result("peer-99"),
            result("teacher"),
            dict(result("52"), meeting_id="8"),
        ],
        gca_metrics=dict(
            status="success",
            student_metrics={"52": {"participation": 0.1}},
            metadata={"name": "李明"},
        ),
        hint_history=[
            dict(status="sent", target_type="student", target_user_id="peer-99", text="私信")
        ],
    )


def candidate(scene="discussion_stall", **changes):
    personal = scene in ("low_participation", "cognitive_deepening")
    base = dict(
        meeting_id="7",
        hint_type=scene,
        target_type="student" if personal else "group",
        target_user_id="52" if personal else None,
        trigger_reason="最近窗口内 52 0 次发言" if scene == "low_participation" else "触发原因",
        evidence=dict(
            silence_seconds=120,
            self_utterances=0,
            scores=[0, 10, 20],
            threshold=0.3,
            group_responsivity=0.1,
        ),
    )
    return base | changes


def output(**changes):
    return (
        dict(
            status="generated",
            trigger_reason=["触发原因"],
            target="group",
            priority="medium",
            hint_content="刚才讨论到了时间片轮转的公平性，能举一个能体现这种公平性的调度例子吗？",
            evidence=["轮转更公平"],
        )
        | changes
    )


@pytest.mark.parametrize(
    "scene,keyword,detail",
    [
        ("discussion_stall", "重启讨论", "silence_seconds"),
        ("low_participation", "私下邀请", "self_utterances"),
        ("off_topic", "重新联系", "relevance_scores"),
        ("no_interaction", "另一位成员", "responsivity_threshold"),
        ("cognitive_deepening", "本人观点", "target_utterances"),
    ],
)
def test_scenes(ctx, scene, keyword, detail):
    c = candidate(scene)
    system, user = gen.build_hint_prompt(c, ctx)
    assert keyword in system
    data = json.loads(user)
    validate_hint_input_fields(data)
    assert set(data) == set(HINT_INPUT_FIELDS)
    assert all(
        s not in user
        for s in ("李明", "52", "peer-99", "旧轮", "别班", "教师原话", "禁止传递", "私信")
    )
    context = json.loads(data["discussion_context"])
    assert detail in context and len(context["utterances"]) == 2
    assert context["utterances"][-1]["text"] == "轮转更公平"
    assert len(data["emotion_result"]) == (1 if c["target_user_id"] else 2)
    assert list(data["gca_metrics"]["student_metrics"].values()) == [{"participation": 0.1}]
    client = Mock(spec=ModelClient)
    client.complete_json.return_value = output(
        target=c["target_type"], trigger_reason=data["trigger_reason"]
    )
    out = gen.generate_hint(c, ctx, client=client)
    assert isinstance(out, HintOutput) and out.trigger_reason == [c["trigger_reason"]]
    assert set(client.complete_json.call_args.kwargs["required_fields"]) == set(out.to_dict())


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"priority": "bad"},
        {"hint_content": "这是什么原因？" + "问" * 30 + "还可以如何改进？"},
        {"evidence": []},
        {"target": "student"},
        {"trigger_reason": ["改写"]},
        {"hint_content": "问" * 29},
        {"hint_content": "问" * 81},
        {"hint_content": "李明" + "问" * 30},
        {"hint_content": "阈值" + "问" * 30},
    ],
)
def test_bad_output(ctx, change):
    client = Mock()
    client.complete_json.return_value = output(**change)
    with pytest.raises(ModelError, match="invalid_output"):
        gen.generate_hint(candidate(), ctx, client=client)


@pytest.mark.parametrize("length", [30, 80])
def test_limits_and_config(ctx, length, monkeypatch):
    # 默认客户端现在由 build_hint_client() 构建：需有 base_url 才会真正实例化。
    monkeypatch.setenv("GCA_MODEL_BASE_URL", "http://localhost:1/v1")
    ctor = Mock()
    monkeypatch.setattr(gen, "ModelClient", ctor)
    ctor.return_value.complete_json.return_value = output(hint_content="问" * length)
    assert gen.generate_hint(candidate(), ctx).status == "generated"
    config = ctor.call_args.args[0]
    assert config.temperature == 0 and config.max_images == 0


def test_no_hint(ctx):
    client = Mock()
    client.complete_json.return_value = output(
        status="no_hint",
        trigger_reason=[],
        target="none",
        hint_content="",
        evidence=[],
        priority="none",
    )
    assert gen.generate_hint(candidate(), ctx, client=client).status == "no_hint"


@pytest.mark.parametrize(
    "error,code",
    [
        (ModelError("timeout"), "timeout"),
        (TimeoutError(), "timeout"),
        (ModelError("server_error"), "server_error"),
        (ConnectionError("private"), "connection_error"),
    ],
)
def test_failure(ctx, error, code):
    client = Mock()
    client.complete_json.side_effect = error
    with pytest.raises(ModelError) as exc:
        gen.generate_hint(candidate(), ctx, client=client)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "scene,changes",
    [
        ("discussion_stall", {"utterances": []}),
        ("off_topic", {"discussion_topic": None}),
        ("cognitive_deepening", {"cognitive_results": []}),
        ("no_interaction", {"meeting_id": "other"}),
    ],
)
def test_missing(ctx, scene, changes):
    vars(ctx).update(changes)
    client = Mock()
    with pytest.raises(ModelError):
        gen.generate_hint(candidate(scene), ctx, client=client)
    client.complete_json.assert_not_called()


@pytest.mark.parametrize("status,task", [("partial", "深入追问"), ("unresolved", "降低上次")])
def test_second_prompt(ctx, status, task):
    c = candidate("cognitive_deepening", round_number=2, parent_hint_id=10)
    ctx.hint_history.append(
        dict(
            id=10,
            meeting_id="7",
            sent_at=4,
            status="sent",
            hint_type=c["hint_type"],
            round_number=1,
            target_user_id="52",
            text="实际发送的问题",
            evaluation_status=status,
        )
    )
    with pytest.raises(ModelError, match="insufficient_evidence"):
        gen.build_hint_prompt(c, ctx)
    ctx.utterances.extend(
        dict(student_id="52", utterance_id=str(i), timestamp=i, text=f"回答{i}")
        for i in range(6, 10)
    )
    system, user = gen.build_hint_prompt(c, ctx)
    replies = json.loads(json.loads(user)["discussion_context"])["target_utterances"]
    assert [row["text"] for row in replies] == ["回答6", "回答7", "回答8"]
    assert task in system and "实际发送的问题" in user
    for changes in (
        dict(evidence_ids=["2", "6", "7"]),
        dict(parent_hint_id=11),
        dict(round_number=3),
        dict(parent_hint_id=None),
    ):
        with pytest.raises(ModelError):
            gen.build_hint_prompt(c | changes, ctx)


def test_recent_ten(ctx):
    ctx.utterances.extend(
        dict(student_id="52", utterance_id=str(i), timestamp=i, text=str(i))
        for i in range(20, 9, -1)
    )
    _, user = gen.build_hint_prompt(candidate(), ctx)
    rows = json.loads(json.loads(user)["discussion_context"])["utterances"]
    assert [r["text"] for r in rows] == list(map(str, range(11, 21)))


def test_zero_speech_target_and_invalid_dimensions(ctx):
    ctx.utterances = [t for t in ctx.utterances if t["student_id"] != "52"]
    ctx.dimension_results[0]["dimensions"]["emotional"]["status"] = "error"
    _, user = gen.build_hint_prompt(candidate("low_participation"), ctx)
    payload = json.loads(user)
    assert payload["emotion_result"] == []
    details = json.loads(payload["discussion_context"])
    assert details["target_student"] != details["utterances"][0]["student_id"]


def test_reject_unrelated_cognitive_evidence(ctx):
    with pytest.raises(ModelError, match="insufficient_evidence"):
        gen.build_hint_prompt(candidate("cognitive_deepening", evidence_ids=["1"]), ctx)


def test_trim_metrics(ctx):
    ctx.gca_metrics["group_metrics"] = {
        "overall_responsivity": {"mean": 0.0, "private": 5},
        "teaching_goal": 12,
    }
    _, user = gen.build_hint_prompt(candidate("no_interaction"), ctx)
    assert json.loads(user)["gca_metrics"]["group_metrics"] == {
        "overall_responsivity": {"mean": 0.0}
    }


def test_attached_evidence_uses_candidate_scope(ctx):
    c = with_multimodal_evidence(
        candidate("cognitive_deepening"),
        ctx.dimension_results,
        meeting_id="7",
        dimensions=("emotional",),
    )
    ctx.dimension_results = []
    _, user = gen.build_hint_prompt(c, ctx)
    assert [row["student_id"] for row in json.loads(user)["emotion_result"]] == ["S1"]
    c["evidence"]["multimodal"][0]["student_id"] = "peer-99"
    assert not json.loads(gen.build_hint_prompt(c, ctx)[1])["emotion_result"]


@pytest.mark.parametrize(
    "first,task", [("resolved", None), ("partial", "深入追问"), ("unresolved", "降低上次")]
)
def test_mock_pipeline(ctx, first, task):
    c = candidate("cognitive_deepening", round_number=1, evidence_ids=["2"])
    client = Mock(spec=ModelClient)
    questions = [
        "你刚才说轮转调度更公平，能举一个两个任务轮流使用处理器的具体例子吗？",
        "如果一个任务用完时间片还没有结束，请说明它接下来如何等待下一次调度。",
    ]
    replies = {
        "resolved": ["时间片到期就切换", "未完成任务排到队尾", "其他任务就能运行"],
        "partial": ["时间片到期", "之后要切换", "细节我还在想"],
        "unresolved": ["我喜欢音乐", "我喜欢篮球", "今天有比赛"],
    }
    reasons = {
        "resolved": "解释了任务切换和重新排队。",
        "partial": "提到切换但未说明排队方式。",
        "unresolved": "三句话均未涉及任务切换。",
    }
    for number in (1, 2):
        client.complete_json.return_value = output(
            target="student", hint_content=questions[number - 1]
        )
        generated = gen.generate_hint(c, ctx, client=client)
        if number == 2:
            system, user = client.complete_json.call_args.args
            assert task in system and "教师修改" in user and questions[0] not in user
            assert c["parent_hint_id"] == 101
        sent = number * 10
        actual = (
            "教师修改：李明，请说明时间片到期时任务如何切换和排队。"
            if number == 1
            else generated.hint_content
        )
        hint = c | dict(
            id=100 + number,
            status="sent",
            sent_at=sent,
            text=actual,
            original_text=generated.hint_content,
            guidance_goal="解释轮转",
            expected_response="描述切换和排队",
        )
        ctx.hint_history.append(hint)
        status = first if number == 1 else "partial"
        answers = replies[status]
        ids = [str(sent + i) for i in range(1, 4)]
        ctx.utterances.extend(
            dict(student_id="52", timestamp=int(uid), text=text, utterance_id=uid)
            for uid, text in zip(ids, answers, strict=True)
        )
        ctx.utterances.append(
            dict(
                student_id="52",
                timestamp=sent + 0.1,
                text="跨组内容",
                meeting_id="99",
                utterance_id="x",
            )
        )
        ctx.cognitive_results.append(
            dict(
                student_id="52",
                utterance_id=ids[1],
                status="success",
                cognitive_types=["opinion_expression"],
            )
        )
        client.complete_json.return_value = dict(
            status=status, reason=reasons[status], citations=[dict(turn=2, quote=answers[1])]
        )
        result, action, window, reason, refs = _assess_responses(hint, ctx, client=client)
        system, user = client.complete_json.call_args.args
        payload = json.loads(user)
        assert "李明" not in user and "跨组内容" not in user and questions[0] not in user
        assert payload["hint"] == actual.replace("李明", "S1")
        assert payload["expected_response"] == hint["expected_response"]
        assert payload["guidance_goal"] == hint["guidance_goal"]
        assert [row["text"] for row in payload["responses"]] == answers
        assert payload["responses"][1]["cognitive_types"] == ["opinion_expression"]
        assert (result, window, reason, refs) == (status, ids, reasons[status], [ids[1]])
        hint["evaluation_status"] = result
        evaluation = dict(
            hint_id=hint["id"],
            round_number=number,
            evaluation_status=result,
            next_action=action,
            evidence_ids=window,
        )
        followup = _followup(hint, evaluation)
        if number == 2 or first == "resolved":
            assert action == "end" and followup is None
            break
        next_number, parent, strategy = followup
        assert strategy == ("deepen" if first == "partial" else "retry_easier")
        c = c | dict(parent_hint_id=parent, round_number=next_number, evidence_ids=window)
    assert client.complete_json.call_count == (4 if task else 2)
