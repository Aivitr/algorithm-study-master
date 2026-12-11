"""使用可核实的原始 ASR 文本进行定性认知分析。"""

import json
from collections.abc import Callable, Mapping, Sequence
from math import isfinite

from gca_engine.engagement.multimodal.prompts.cognitive import COGNITIVE_PROMPT
from gca_engine.engagement.multimodal.protocols import MultimodalResult, validate_timestamp
from gca_engine.preprocessing.chinese import normalize_text
from gca_engine.schemas import Utterance

COGNITIVE_MODEL = "qwen3.8-flash"


class CognitiveNoInput(ValueError):
    """没有可可靠归属给目标学生的可用文本。"""


class CognitiveNoEvidence(ValueError):
    """模型未发现有充分证据的认知活动。"""


class CognitiveModelError(ValueError):
    """模型请求或结果校验失败。"""


def _prepare_turns(
    meeting_id: str,
    utterances: Sequence[Utterance],
    original_text_by_id: Mapping[str, str],
    verified_speaker_by_id: Mapping[str, str],
    round_by_id: Mapping[str, str] | None,
) -> list[dict]:
    by_id: dict[str, Utterance] = {}
    conflicting_ids: set[str] = set()
    for utterance in utterances:
        previous = by_id.setdefault(utterance.utterance_id, utterance)
        if previous != utterance:
            conflicting_ids.add(utterance.utterance_id)

    turns = []
    for utterance_id, utterance in by_id.items():
        if utterance_id in conflicting_ids or utterance.meeting_id != meeting_id:
            continue
        speaker_id = verified_speaker_by_id.get(utterance_id)
        if not speaker_id or speaker_id != utterance.speaker_id:
            continue
        original_text = original_text_by_id.get(utterance_id)
        if not isinstance(original_text, str):
            continue
        cleaned = normalize_text(original_text)
        if not cleaned or cleaned != normalize_text(utterance.text):
            continue
        if isinstance(utterance.timestamp, float) and not isfinite(utterance.timestamp):
            continue
        turn = {
            "utterance_id": utterance_id,
            "speaker_id": speaker_id,
            "timestamp_seconds": utterance.timestamp,
            "original_text": original_text,
        }
        if round_by_id is not None and round_by_id.get(utterance_id):
            turn["round"] = round_by_id[utterance_id]
        turns.append(turn)
    return sorted(turns, key=lambda turn: (turn["timestamp_seconds"], turn["utterance_id"]))


def analyze_cognitive(
    *,
    meeting_id: str,
    student_id: str,
    timestamp: str,
    utterances: Sequence[Utterance],
    original_text_by_id: Mapping[str, str],
    verified_speaker_by_id: Mapping[str, str],
    request_model: Callable[[str, str, str], str],
    discussion_topic: str | None = None,
    task_requirements: str | None = None,
    discussion_context: str | None = None,
    round_by_id: Mapping[str, str] | None = None,
) -> MultimodalResult:
    """本地认知接入点。调用方仅传入授权时间窗内的发言和已核实的归属。

    两个映射使用同一课堂的 Utterance.utterance_id。原文应来自对应的 Transcript.content，
    身份映射只能来自调用方确认可靠的证据。request_model 是本地测试和适配接缝，
    接收模型名、系统 Prompt、讨论数据 JSON，返回模型生成的 JSON 文本。
    """
    validate_timestamp(timestamp)
    if not isinstance(meeting_id, str) or not meeting_id.strip():
        raise ValueError("meeting_id 必须为非空字符串")
    if not isinstance(student_id, str) or not student_id.strip():
        raise ValueError("student_id 必须为非空字符串")

    turns = _prepare_turns(
        meeting_id, utterances, original_text_by_id, verified_speaker_by_id, round_by_id
    )
    target_texts = {turn["original_text"] for turn in turns if turn["speaker_id"] == student_id}
    context_texts = {turn["original_text"] for turn in turns if turn["speaker_id"] != student_id}
    eligible_texts = target_texts - context_texts
    if not eligible_texts:
        raise CognitiveNoInput("没有可可靠归属给目标学生的发言原文")

    payload = {
        "student_id": student_id,
        "timestamp": timestamp,
        "discussion_topic": discussion_topic,
        "task_requirements": task_requirements,
        "discussion_context": discussion_context,
        "utterances": turns,
    }
    try:
        raw = request_model(
            COGNITIVE_MODEL, COGNITIVE_PROMPT, json.dumps(payload, ensure_ascii=False)
        )
    except TimeoutError:
        raise CognitiveModelError("认知模型请求超时") from None
    except Exception:
        raise CognitiveModelError("认知模型请求失败") from None

    try:
        result = MultimodalResult.from_json(raw)
    except (ValueError, RecursionError):
        raise CognitiveModelError("认知模型返回无效 JSON 或未通过协议校验") from None
    if (result.dimension, result.student_id, result.timestamp) != (
        "cognitive",
        student_id,
        timestamp,
    ):
        raise CognitiveModelError("认知模型返回的维度、学生或分析时间与输入不符")
    if not result.evidence:
        raise CognitiveNoEvidence("模型未提供足以支持认知分类的证据")
    if any(item["original_text"] not in eligible_texts for item in result.evidence):
        raise CognitiveModelError("认知证据与可归属的目标学生原文不一致")
    return result
