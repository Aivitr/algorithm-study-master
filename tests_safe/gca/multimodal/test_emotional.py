"""情感维度多模态分析测试（负责人：岳柔）。

覆盖任务文档 2.2 第五步要求的四类情况，外加统一协议结构与落库适配：

1. 正常分析（含中文标签、复合标签、代码块等真实模型的脏输出）
2. 输出结构符合统一 JSON 协议
3. 异常处理（无画面、非法标签、缺证据、调用失败、非 JSON）
4. 落库适配（九类标签 -> 旧词表）

全部用假客户端，不联网、不消耗 API 额度。
"""

import pytest

from gca_engine.engagement.multimodal.emotional import (
    PROTOCOL_FIELDS,
    STATUS_ERROR,
    STATUS_NO_INPUT,
    STATUS_SUCCESS,
    analyze_emotional_multimodal,
    to_emotion_log_fields,
    to_legacy_label,
)
from gca_engine.engagement.multimodal.prompts.emotional import (
    EMOTION_LABELS,
    LABEL_ALIASES,
)


class ModelError(Exception):
    """与公共封装 ``client.ModelError`` 同形的异常。

    本地定义是为了让本文件不依赖 ``openai`` SDK：本模块只用到 ``exc.code``，
    不关心异常的具体类型，这里正好把这条约定也测掉。
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


#: 最小 JPEG / PNG 头。本模块只按文件头识别格式，不校验图片内容。
JPEG = b"\xff\xd8\xff\xe0fake-jpeg-body"
PNG = b"\x89PNG\r\n\x1a\nfake-png-body"


class FakeClient:
    """记录调用参数的假客户端，签名与公共封装 ``complete_json`` 一致。"""

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = []

    def complete_json(self, system, text, *, images=(), required_fields=()):
        self.calls.append(
            {
                "system": system,
                "text": text,
                "images": list(images),
                "required_fields": tuple(required_fields),
            }
        )
        if self.error is not None:
            raise self.error
        return self.payload


def payload(label="interest", description="目光跟随发言者", evidence=None):
    if evidence is None:
        evidence = ["目光跟随发言者，身体略前倾"]
    return {"emotion_label": label, "description": description, "evidence": evidence}


class TestSuccessPath:
    def test_正常分析返回统一结构(self):
        result = analyze_emotional_multimodal("u001", [JPEG], client=FakeClient(payload()))

        assert result["status"] == STATUS_SUCCESS
        assert result["dimension"] == "emotional"
        assert result["student_id"] == "u001"
        assert result["analysis"]["emotion_label"] == "interest"
        assert result["analysis"]["description"] == "目光跟随发言者"
        assert result["evidence"] == ["目光跟随发言者，身体略前倾"]
        assert "error" not in result

    def test_结果包含全部必填字段(self):
        result = analyze_emotional_multimodal("u001", [JPEG], client=FakeClient(payload()))
        for field in PROTOCOL_FIELDS:
            assert field in result, f"缺少必填字段 {field}"

    def test_结果可序列化(self):
        import json

        result = analyze_emotional_multimodal("u001", [JPEG], client=FakeClient(payload()))
        assert "interest" in json.dumps(result, ensure_ascii=False)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("困惑", "confusion"),
            ("挫折", "frustration"),
            ("无聊", "boredom"),
            ("焦虑", "anxiety"),
            ("愤怒", "anger"),
        ],
    )
    def test_中文标签被收敛到规范标签(self, raw, expected):
        result = analyze_emotional_multimodal("u001", [JPEG], client=FakeClient(payload(label=raw)))
        assert result["status"] == STATUS_SUCCESS
        assert result["analysis"]["emotion_label"] == expected

    def test_复合标签取第一个可识别项(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(payload(label="confusion|frustration"))
        )
        assert result["analysis"]["emotion_label"] == "confusion"

    def test_标签大小写和空格被规整(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(payload(label="  Interest "))
        )
        assert result["analysis"]["emotion_label"] == "interest"

    def test_neutral允许没有证据(self):
        result = analyze_emotional_multimodal(
            "u001",
            [JPEG],
            client=FakeClient(payload(label="neutral", description="无明显情绪表现", evidence=[])),
        )
        assert result["status"] == STATUS_SUCCESS
        assert result["analysis"]["emotion_label"] == "neutral"
        assert result["evidence"] == []

    def test_证据去重并截断(self):
        duplicated = ["同一句证据", "同一句证据", "第二条", "", "  ", "第三条"]
        result = analyze_emotional_multimodal(
            "u001",
            [JPEG],
            client=FakeClient(payload(evidence=duplicated)),
            max_evidence=2,
        )
        assert result["evidence"] == ["同一句证据", "第二条"]

    def test_帧数超限时抽样(self):
        client = FakeClient(payload())
        frames = [JPEG] * 10
        analyze_emotional_multimodal("u001", frames, client=client, max_frames=3)
        assert len(client.calls[0]["images"]) == 3

    def test_上下文与时间戳进入prompt(self):
        client = FakeClient(payload())
        analyze_emotional_multimodal(
            "u001",
            [JPEG],
            client=client,
            timestamp="2026-12-11T16:00:00+08:00",
            discussion_context="人工智能在医学中的应用",
        )
        text = client.calls[0]["text"]
        assert "u001" in text
        assert "2026-12-11T16:00:00+08:00" in text
        assert "人工智能在医学中的应用" in text

    def test_必填字段交给公共封装校验(self):
        client = FakeClient(payload())
        analyze_emotional_multimodal("u001", [JPEG], client=client)
        assert client.calls[0]["required_fields"] == (
            "emotion_label",
            "description",
            "evidence",
        )


class TestImageEncoding:
    def test_JPEG编码成正确前缀(self):
        client = FakeClient(payload())
        analyze_emotional_multimodal("u001", [JPEG], client=client)
        image = client.calls[0]["images"][0]
        assert image.startswith("data:image/jpeg;base64,")

    def test_PNG编码成正确前缀(self):
        client = FakeClient(payload())
        analyze_emotional_multimodal("u001", [PNG], client=client)
        image = client.calls[0]["images"][0]
        assert image.startswith("data:image/png;base64,")

    def test_多帧按传入顺序发送(self):
        client = FakeClient(payload())
        analyze_emotional_multimodal("u001", [JPEG, PNG], client=client)
        images = client.calls[0]["images"]
        assert len(images) == 2
        assert images[0].startswith("data:image/jpeg")
        assert images[1].startswith("data:image/png")


class TestAbnormalPath:
    def test_没有画面返回no_input(self):
        result = analyze_emotional_multimodal("u001", [], client=FakeClient(payload()))
        assert result["status"] == STATUS_NO_INPUT
        assert result["analysis"]["emotion_label"] is None
        assert result["evidence"] == []

    def test_非法标签判为错误而不是降级(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(payload(label="hungry"))
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "invalid_label"

    def test_非neutral缺少证据判为错误(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(payload(label="frustration", evidence=[]))
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "missing_evidence"

    def test_公共封装的错误码被保留(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(error=ModelError("rate_limited"))
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "rate_limited"

    @pytest.mark.parametrize(
        "code",
        ["timeout", "connection_error", "server_error", "request_rejected", "invalid_json"],
    )
    def test_各种模型错误都不抛异常(self, code):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(error=ModelError(code))
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == code

    def test_普通异常归为model_call_failed(self):
        result = analyze_emotional_multimodal(
            "u001", [JPEG], client=FakeClient(error=RuntimeError("连接超时"))
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "model_call_failed"
        assert "连接超时" in result["error"]["message"]

    def test_返回非字典判为错误(self):
        result = analyze_emotional_multimodal("u001", [JPEG], client=FakeClient(payload="不是字典"))
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "invalid_model_output"

    def test_画面类型不支持判为错误(self):
        result = analyze_emotional_multimodal("u001", [12345], client=FakeClient(payload()))
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "invalid_frame"

    def test_非JPEG_PNG格式判为错误(self):
        result = analyze_emotional_multimodal(
            "u001", [b"GIF89a-not-supported"], client=FakeClient(payload())
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "invalid_frame"

    def test_画面路径不存在判为错误(self):
        result = analyze_emotional_multimodal(
            "u001", ["storage/not-exists.jpg"], client=FakeClient(payload())
        )
        assert result["status"] == STATUS_ERROR
        assert result["error"]["code"] == "invalid_frame"

    def test_空student_id抛ValueError(self):
        with pytest.raises(ValueError):
            analyze_emotional_multimodal("  ", [JPEG], client=FakeClient(payload()))

    def test_错误时也会调用模型前的短路(self):
        """非法画面不应该发出请求，省额度。"""
        client = FakeClient(payload())
        analyze_emotional_multimodal("u001", [12345], client=client)
        assert client.calls == []


class TestLabelMapping:
    def test_九类标签都有旧词表映射(self):
        for label in EMOTION_LABELS:
            mapped = to_legacy_label(label)
            assert isinstance(mapped, str)
            assert mapped

    def test_旧词表映射落在已知集合内(self):
        known = {
            "happy",
            "excited",
            "surprised",
            "calm",
            "neutral",
            "thinking",
            "confused",
            "sad",
            "angry",
        }
        for label in EMOTION_LABELS:
            assert to_legacy_label(label) in known, label

    def test_别名表指向九类枚举(self):
        for alias, target in LABEL_ALIASES.items():
            assert target in EMOTION_LABELS, alias

    def test_None原样返回(self):
        assert to_legacy_label(None) is None


class TestEmotionLogAdapter:
    def _success(self, label):
        return {
            "status": STATUS_SUCCESS,
            "analysis": {"emotion_label": label, "description": "d"},
            "evidence": ["e"],
        }

    def test_默认按旧词表映射(self):
        fields = to_emotion_log_fields(self._success("interest"), body_action="normal_gesture")
        assert fields["emotion_type"] == "thinking|normal_gesture"
        assert fields["intensity"] is None

    def test_保留九类标签模式(self):
        fields = to_emotion_log_fields(
            self._success("frustration"),
            body_action="normal_gesture",
            keep_extended_labels=True,
        )
        assert fields["emotion_type"] == "frustration|normal_gesture"

    def test_没有行为时只有标签(self):
        fields = to_emotion_log_fields(self._success("anger"))
        assert fields["emotion_type"] == "angry"

    def test_切片内秒数写入video_start_time(self):
        fields = to_emotion_log_fields(self._success("neutral"), video_start_time=12.5)
        assert fields["video_start_time"] == 12.5

    def test_未提供秒数时不写该字段(self):
        fields = to_emotion_log_fields(self._success("neutral"))
        assert "video_start_time" not in fields

    def test_失败结果不入库(self):
        failed = {"status": STATUS_ERROR, "analysis": {"emotion_label": None}}
        assert to_emotion_log_fields(failed) is None

    def test_无输入结果不入库(self):
        empty = {"status": STATUS_NO_INPUT, "analysis": {"emotion_label": None}}
        assert to_emotion_log_fields(empty) is None


def test_failure_does_not_echo_provider_payload():
    result = analyze_emotional_multimodal(
        "u001", [JPEG], client=FakeClient(error=RuntimeError("private-payload"))
    )
    assert result["status"] == STATUS_ERROR
    assert "private-payload" not in str(result)


def test_empty_description_is_not_success():
    result = analyze_emotional_multimodal(
        "u001", [JPEG], client=FakeClient(payload(description=" "))
    )
    assert result["status"] == STATUS_ERROR
    assert result["error"]["code"] == "invalid_description"
