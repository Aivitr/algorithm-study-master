"""下一阶段 Hint 的公共结构：HintContext、HintEvaluation。

- HintContext：一次检测用到的全部输入快照（由 app/services/hint_context_service.py 产出）。
- HintEvaluation：认知深化两轮的评估结果（成员二产出，成员三保存）。

字段口径见 docs/multimodal_hint_design_next.md §3.1、§3.5。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite

# 评估状态与下一步动作（设计文档 §3.5）
EVALUATION_STATUSES = (
    "resolved",
    "partial",
    "unresolved",
    "insufficient",
    "not_required",
)
NEXT_ACTIONS = ("end", "deepen", "retry_easier", "stop")

# HintContext.utterances[].relevance_status 的取值：
#   valid   = 相关度评分有效（可以参与 off_topic 判定）
#   missing = 没评上（数据不足，不能当低分）
#   invalid = 评分异常/兜底值（同样不能当低分）
RELEVANCE_STATUSES = ("valid", "missing", "invalid")


@dataclass
class HintContext:
    """一次 Hint 检测的输入快照。

    Attributes:
        meeting_id:       课堂 ID（字符串）。
        meeting_status:   meeting.status（只有 running 才检测）。
        now:              当前时刻（课堂相对秒数，与 Utterance.timestamp 同一零点）。
        discussion_topic: 课堂主题（来自 meeting.topic；没有就 ""）。
                          生成时直接填 Hint 输入的 discussion_topic。
        stage:            讨论阶段（没有值就 "讨论中"）。
                          生成时直接填 Hint 输入的 stage。
        online_students:  在线学生 user_id（字符串）列表。
        utterances:       有效学生发言，每项是 dict：
                          utterance_id / student_id / text / timestamp / end_time /
                          relevance_score / relevance_status。
        gca_metrics:      analyze_meeting_metrics() 的输出（GroupAnalysisResult.to_dict()）。
        cognitive_results: 认知标签，每项是 dict：
                          student_id / utterance_id / cognitive_types / description / status。
        dimension_results: analyze_multimodal() 的返回，每人一份。
        hint_history:     历史 Hint 与状态。
    """

    meeting_id: str
    meeting_status: str
    now: float
    discussion_topic: str = ""
    stage: str = "讨论中"
    online_students: list[str] = field(default_factory=list)
    utterances: list[dict] = field(default_factory=list)
    gca_metrics: dict = field(default_factory=dict)
    cognitive_results: list[dict] = field(default_factory=list)
    dimension_results: list[dict] = field(default_factory=list)
    hint_history: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.meeting_id, str) or not self.meeting_id.strip():
            raise ValueError("meeting_id 必须是非空字符串")
        if not isinstance(self.meeting_status, str) or not self.meeting_status.strip():
            raise ValueError("meeting_status 必须是非空字符串")
        if (
            isinstance(self.now, bool)
            or not isinstance(self.now, (int, float))
            or not isfinite(float(self.now))
            or self.now < 0
        ):
            raise ValueError("now 必须是 >= 0 的有限数字（课堂相对秒数）")
        if not isinstance(self.discussion_topic, str):
            raise ValueError("discussion_topic 必须是字符串")
        if not isinstance(self.stage, str):
            raise ValueError("stage 必须是字符串")
        for name in (
            "online_students",
            "utterances",
            "cognitive_results",
            "dimension_results",
            "hint_history",
        ):
            if not isinstance(getattr(self, name), list):
                raise ValueError(f"{name} 必须是 list")
        if not isinstance(self.gca_metrics, dict):
            raise ValueError("gca_metrics 必须是 dict")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HintEvaluation:
    """认知深化一轮的评估结果（设计文档 §3.5）。"""

    hint_id: int
    round_number: int
    evaluation_status: str
    evaluation_reason: str
    evidence_ids: list[str] = field(default_factory=list)
    next_action: str = "end"

    def __post_init__(self) -> None:
        if isinstance(self.hint_id, bool) or not isinstance(self.hint_id, int) or self.hint_id < 1:
            raise ValueError("hint_id 必须是正整数")
        if (
            isinstance(self.round_number, bool)
            or not isinstance(self.round_number, int)
            or self.round_number not in (1, 2)
        ):
            raise ValueError("round_number 只能是 1 或 2")
        if self.evaluation_status not in EVALUATION_STATUSES:
            raise ValueError(f"evaluation_status 必须是 {EVALUATION_STATUSES} 之一")
        if self.next_action not in NEXT_ACTIONS:
            raise ValueError(f"next_action 必须是 {NEXT_ACTIONS} 之一")
        if not isinstance(self.evaluation_reason, str):
            raise ValueError("evaluation_reason 必须是字符串")
        if not isinstance(self.evidence_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in self.evidence_ids
        ):
            raise ValueError("evidence_ids 必须是字符串列表")

    def to_dict(self) -> dict:
        return asdict(self)
