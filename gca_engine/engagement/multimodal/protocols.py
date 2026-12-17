"""三维多模态 JSON 协议，参见 docs/multimodal_api_protocol.md。"""

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime

from gca_engine.engagement.protocols import DIMENSIONS

ANALYSIS_STATUSES = ("success", "no_input", "error")
EMOTION_LABELS = (
    "interest",
    "enjoyment",
    "confusion",
    "frustration",
    "boredom",
    "anxiety",
    "sadness",
    "anger",
    "neutral",
)
BEHAVIOR_TYPES = (
    "participation_behavior",
    "communication_behavior",
    "listening_behavior",
    "operation_behavior",
)
COGNITIVE_TYPES = (
    "opinion_expression",
    "analytical_reasoning",
    "questioning",
    "knowledge_application",
    "reflection",
    "elaboration",
)
HINT_INPUT_FIELDS = (
    "group_id",
    "discussion_topic",
    "stage",
    "trigger_reason",
    "gca_metrics",
    "emotion_result",
    "behavior_result",
    "cognitive_result",
    "discussion_context",
    "recent_hints",
)

_ENVELOPE_FIELDS = {
    "dimension": str,
    "student_id": str,
    "timestamp": str,
    "status": str,
    "analysis": dict,
    "evidence": list,
}
_HINT_OUTPUT_FIELDS = {
    "status": str,
    "trigger_reason": list,
    "hint_content": str,
    "target": str,
    "evidence": list,
    "priority": str,
}
_ISO_TIME = re.compile(
    r"[0-9]{2}(?::?[0-9]{2}(?::?[0-9]{2})?)?(?:[.,][0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?"
)


def _check_fields(value: object, fields: dict, name: str) -> dict:
    if not isinstance(value, dict) or value.keys() != fields.keys():
        raise ValueError(f"{name} 字段必须为 {', '.join(fields)}")
    for key, expected in fields.items():
        item = value[key]
        if not isinstance(item, expected) or (expected is int and isinstance(item, bool)):
            raise ValueError(f"{name}.{key} 类型不符")
    return value


def validate_timestamp(timestamp: str) -> None:
    if isinstance(timestamp, str):
        _, separator, time = timestamp.partition("T")
        if separator and _ISO_TIME.fullmatch(time):
            try:
                datetime.fromisoformat(timestamp)
                return
            except ValueError:
                pass
    raise ValueError("timestamp 必须是 ISO 8601 日期时间")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("JSON 对象包含重复字段")
    return value


def _invalid_constant(_value: str) -> None:
    raise ValueError("JSON 不能包含 NaN 或 Infinity")


def _load_object(raw: str) -> dict:
    if not isinstance(raw, str):
        raise ValueError("结果必须为 JSON 文本")
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("JSON 顶层必须为对象")
    return value


def validate_result_envelope(value: object) -> None:
    """校验所有状态共用的外层字段，不承诺异常状态的内部结构。"""
    envelope = _check_fields(value, _ENVELOPE_FIELDS, "三维结果")
    if envelope["dimension"] not in DIMENSIONS:
        raise ValueError("dimension 不在三维枚举中")
    if not envelope["student_id"].strip():
        raise ValueError("student_id 必须标识学生")
    validate_timestamp(envelope["timestamp"])
    if envelope["status"] not in ANALYSIS_STATUSES:
        raise ValueError("status 不在多模态分析状态枚举中")


def _validate_dimension_content(dimension: str, analysis: dict, evidence: list) -> None:
    if dimension == "emotional":
        _check_fields(analysis, {"emotion_label": str, "description": str}, "analysis")
        if analysis["emotion_label"] not in EMOTION_LABELS:
            raise ValueError("emotion_label 不在情感枚举中")
        if not analysis["description"].strip():
            raise ValueError("情感 analysis.description 必须包含描述内容")
        _check_string_array(evidence, "情感 evidence")
        if any(not item.strip() for item in evidence):
            raise ValueError("情感 evidence 项必须包含可观察线索")
        return

    if dimension == "behavioral":
        behavior_fields = dict.fromkeys((*BEHAVIOR_TYPES, "behavior_changes"), (str, type(None)))
        _check_fields(analysis, behavior_fields, "analysis")
        evidence_fields = {
            "frame_index": int,
            "timestamp": str,
            "behavior_type": str,
            "description": str,
        }
        for item in evidence:
            _check_fields(item, evidence_fields, "evidence 项")
            if item["behavior_type"] not in BEHAVIOR_TYPES:
                raise ValueError("behavior_type 不在行为枚举中")
            if item["frame_index"] < 1:
                raise ValueError("行为 evidence.frame_index 必须从 1 开始")
            if not item["timestamp"].strip() or not item["description"].strip():
                raise ValueError("行为 evidence 必须包含帧时间位置和行为描述")
        return

    _check_fields(analysis, {"cognitive_types": list, "description": str}, "analysis")
    types = analysis["cognitive_types"]
    if any(kind not in COGNITIVE_TYPES for kind in types):
        raise ValueError("cognitive_types 包含非法认知类型")
    evidence_fields = {"original_text": str, "cognitive_type": str, "description": str}
    for item in evidence:
        _check_fields(item, evidence_fields, "evidence 项")
        if not item["original_text"].strip() or not item["description"].strip():
            raise ValueError("认知证据必须包含原文和分类理由")
    if {item["cognitive_type"] for item in evidence} != set(types):
        raise ValueError("cognitive_types 必须与证据中的认知类型一致")


@dataclass
class MultimodalResult:
    """已确定内部结构的三维成功结果。"""

    dimension: str
    student_id: str
    timestamp: str
    status: str
    analysis: dict
    evidence: list

    def __post_init__(self) -> None:
        self._validate()

    def _validate(self) -> None:
        validate_result_envelope(vars(self))
        if self.status != "success":
            if self.analysis or self.evidence:
                raise ValueError("非成功状态要求空对象 analysis 和空数组 evidence")
            return
        _validate_dimension_content(self.dimension, self.analysis, self.evidence)

    @classmethod
    def from_dict(cls, value: dict) -> "MultimodalResult":
        _check_fields(value, _ENVELOPE_FIELDS, "三维结果")
        return cls(**value)

    @classmethod
    def from_json(cls, raw: str) -> "MultimodalResult":
        return cls.from_dict(_load_object(raw))

    def to_dict(self) -> dict:
        self._validate()
        return asdict(self)


def validate_hint_input_fields(value: object) -> None:
    """仅校验已列出的字段名称及已提供的非 null 基础字段类型。"""
    if not isinstance(value, dict) or value.keys() - set(HINT_INPUT_FIELDS):
        raise ValueError("Hint 输入必须是仅包含已约定字段的对象")
    for key in ("group_id", "discussion_topic", "stage", "discussion_context"):
        if value.get(key) is not None and not isinstance(value[key], str):
            raise ValueError(f"Hint 输入 {key} 必须是字符串")
    if value.get("trigger_reason") is not None:
        _check_string_array(value["trigger_reason"], "trigger_reason")
    if value.get("gca_metrics") is not None and not isinstance(value["gca_metrics"], dict):
        raise ValueError("Hint 输入 gca_metrics 必须是对象")
    if value.get("recent_hints") is not None and not isinstance(value["recent_hints"], list):
        raise ValueError("Hint 输入 recent_hints 必须是数组")


def _check_string_array(value: object, name: str) -> None:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{name} 必须是字符串数组")


@dataclass
class HintOutput:
    """后续 Hint 模型的 JSON 输出，供协议测试和对接使用。"""

    status: str
    trigger_reason: list[str]
    hint_content: str
    target: str
    evidence: list[str]
    priority: str

    def __post_init__(self) -> None:
        self._validate()

    def _validate(self) -> None:
        _check_fields(vars(self), _HINT_OUTPUT_FIELDS, "Hint 输出")
        _check_string_array(self.trigger_reason, "trigger_reason")
        _check_string_array(self.evidence, "evidence")
        if self.status not in ("generated", "no_hint"):
            raise ValueError("非法 Hint 状态")
        if self.target not in ("group", "student", "none"):
            raise ValueError("非法 Hint 目标")
        if self.priority not in ("low", "medium", "high", "none"):
            raise ValueError("非法 Hint 优先级")
        if self.status == "generated":
            if not self.hint_content.strip():
                raise ValueError("generated 的 hint_content 必须包含引导建议")
            for name, items in (
                ("trigger_reason", self.trigger_reason),
                ("evidence", self.evidence),
            ):
                if not items or any(not item.strip() for item in items):
                    raise ValueError(f"generated 的 {name} 不能为空数组，且每项必须包含内容")
            if self.target == "none":
                raise ValueError("generated 的 target 必须为 group 或 student")
        elif (
            self.trigger_reason
            or self.hint_content
            or self.target != "none"
            or self.evidence
            or self.priority != "none"
        ):
            raise ValueError("no_hint 必须使用文档约定的空结果结构")

    @classmethod
    def from_dict(cls, value: dict) -> "HintOutput":
        _check_fields(value, _HINT_OUTPUT_FIELDS, "Hint 输出")
        return cls(**value)

    @classmethod
    def from_json(cls, raw: str) -> "HintOutput":
        return cls.from_dict(_load_object(raw))

    def to_dict(self) -> dict:
        self._validate()
        return asdict(self)
