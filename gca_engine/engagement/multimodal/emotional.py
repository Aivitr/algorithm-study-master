"""情感维度：多模态大模型分析实现（负责人：岳柔）。

和 ``gca_engine/engagement/emotional.py`` 的区别
------------------------------------------------
``gca_engine/engagement/emotional.py`` 是**第二阶段**的统计层：读已有的
``EmotionLog`` 记录，算出情绪分布、覆盖率、时间趋势等量化指标，不调用模型。

本模块是**第三阶段**的多模态分析层：把一名学生在一段视频切片中的若干帧画面
交给多模态大模型，按九类情绪标准产出一份带证据的**定性**结论，输出任务文档
2.2 规定的统一 JSON。

两者互不替代，也不共享数据：本模块的结果不参与 GCA 指标计算，默认也不写
``EmotionLog``（写入会和量化轨道耦合，详见 ``to_emotion_log_fields``）。

对外接口
--------
``analyze_emotional_multimodal()`` 是本模块唯一入口，返回可直接
``json.dumps`` 的 dict（统一协议要求的六个字段）。

模型调用走公共封装 ``multimodal/client.py``（陈虹宇，PR #114），本模块只负责
Prompt 组装、输出收敛与协议校验。

依赖约束
--------
``gca_engine`` 不新增第三方依赖。本模块只用标准库；只有把 numpy 数组当帧
传进来时，才会惰性 ``import cv2`` 做编码——传图片字节或文件路径则不需要
OpenCV。
"""

from __future__ import annotations

import base64
import re
from datetime import datetime
from typing import Any, Protocol, Sequence

from gca_engine.engagement.multimodal.prompts.emotional import (
    EMOTION_DIMENSION,
    EMOTION_LABELS,
    LABEL_ALIASES,
    MAX_EVIDENCE,
    MAX_FRAMES,
    OUTPUT_FIELDS,
    SYSTEM_PROMPT,
    build_user_prompt,
)

#: 统一协议要求的必填字段（任务文档 2.2 外层字段表）。
PROTOCOL_FIELDS: tuple[str, ...] = (
    "dimension",
    "student_id",
    "timestamp",
    "status",
    "analysis",
    "evidence",
)

#: 分析状态取值。no_input 表示没有可用画面，不是错误。
STATUS_SUCCESS = "success"
STATUS_NO_INPUT = "no_input"
STATUS_ERROR = "error"

#: 九类标签到第二阶段九类旧词表的有损映射。
#: 旧词表（app/core/emotions.py）只有 happy/excited/surprised/calm/neutral/
#: thinking/confused/sad/angry，容不下兴趣、愉悦、挫折、无聊、焦虑的区分。
#: 首选方案是把九类扩进 ``gca_engine/engagement/emotional.py`` 的
#: ``KNOWN_EMOTIONS``（否则统计层会**直接丢弃**这些记录）；无法扩展时
#: 才用本映射兜底，它是有损的。
LEGACY_LABEL_MAP: dict[str, str] = {
    "interest": "thinking",
    "enjoyment": "happy",
    "confusion": "confused",
    "frustration": "sad",
    "boredom": "neutral",
    "anxiety": "confused",
    "sadness": "sad",
    "anger": "angry",
    "neutral": "neutral",
}


class ModelCallError(RuntimeError):
    """模型调用失败。

    保留公共封装 ``ModelError.code`` 的固定错误码，便于排查；调用方通常
    不需要捕获它，因为入口函数会把失败转成 ``status="error"``。
    """

    def __init__(self, message: str, *, code: str = "model_call_failed") -> None:
        super().__init__(message)
        self.code = code


class ModelOutputError(ValueError):
    """模型有返回，但内容不符合统一协议（非法标签、缺证据等）。"""

    def __init__(self, message: str, *, code: str = "invalid_model_output") -> None:
        super().__init__(message)
        self.code = code


class CompleteJsonClient(Protocol):
    """本模块对公共封装的全部期望。

    ``multimodal/client.py`` 的 ``ModelClient`` 正好满足它；测试里可以注入任何
    同签名的假对象。用 Protocol 而不是直接标注具体类，是为了让本模块不依赖
    第三方 SDK 的具体类型，测试也不必构造真实 SDK。
    """

    def complete_json(
        self,
        system: str,
        text: str,
        *,
        images: Sequence[str] = (),
        required_fields: Sequence[str] = (),
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------- 帧预处理

_JPEG_MAGIC = b"\xff\xd8"
_PNG_MAGIC = b"\x89PNG"


def _looks_like_ndarray(image: Any) -> bool:
    """不 import numpy 也能判断是不是 ndarray（鸭子类型）。"""
    return hasattr(image, "shape") and hasattr(image, "dtype") and hasattr(image, "tobytes")


def _sniff_format(data: bytes) -> str:
    """按文件头判断格式。公共封装只接受 jpeg / png 的 data url。"""
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_JPEG_MAGIC):
        return "jpeg"
    raise ValueError("画面格式不是 JPEG 或 PNG")


def _encode_frame(image: Any) -> tuple[bytes, str]:
    """把一帧统一编码成 (字节, 格式)。"""
    if isinstance(image, (bytes, bytearray, memoryview)):
        data = bytes(image)
        if not data:
            raise ValueError("画面字节为空")
        return data, _sniff_format(data)

    if isinstance(image, str):
        with open(image, "rb") as handle:
            data = handle.read()
        if not data:
            raise ValueError(f"画面文件为空：{image}")
        return data, _sniff_format(data)

    if _looks_like_ndarray(image):
        import cv2  # 惰性导入：只有用 ndarray 时才需要 OpenCV

        ok, buffer = cv2.imencode(".jpg", image)
        if not ok:
            raise ValueError("OpenCV 编码画面失败")
        return bytes(buffer.tobytes()), "jpeg"

    raise TypeError(f"不支持的画面类型：{type(image).__name__}")


def _to_data_url(image: Any) -> str:
    """编码成 ``data:image/<fmt>;base64,...``，这是公共封装要求的入参形态。"""
    data, fmt = _encode_frame(image)
    return f"data:image/{fmt};base64,{base64.b64encode(data).decode('ascii')}"


def _subsample(frames: list[Any], limit: int) -> list[Any]:
    """帧数超限时等间隔抽样，保留首尾，避免只看开头。

    去重按**下标**而不是对象身份：四舍五入可能让两个抽样位落到同一个下标，
    但"内容相同而位置不同"的帧是合法的，不能因为对象是同一个就压掉。
    """
    if limit <= 0 or len(frames) <= limit:
        return frames
    if limit == 1:
        return [frames[len(frames) // 2]]
    step = (len(frames) - 1) / (limit - 1)
    indices = sorted({round(index * step) for index in range(limit)})
    return [frames[index] for index in indices]


# ---------------------------------------------------------------- 输出收敛


def _coerce_label(raw: Any) -> str:
    """把模型给的标签收敛到九类枚举；收敛不了就报错，不猜。"""
    if not isinstance(raw, str):
        raise ModelOutputError("emotion_label 缺失或类型错误", code="invalid_label")

    candidate = raw.strip().lower().replace(" ", "_").replace("-", "_")
    if not candidate:
        raise ModelOutputError("emotion_label 为空", code="invalid_label")

    if candidate in EMOTION_LABELS:
        return candidate
    if candidate in LABEL_ALIASES:
        return LABEL_ALIASES[candidate]

    # 复合标签（"confusion|frustration"、"confused, bored"）取第一个可识别项
    for part in re.split(r"[|/,;]+", candidate):
        part = part.strip()
        if part in EMOTION_LABELS:
            return part
        if part in LABEL_ALIASES:
            return LABEL_ALIASES[part]

    raise ModelOutputError("不在九类枚举内的情绪标签", code="invalid_label")


def _normalize_evidence(raw: Any, limit: int) -> list[str]:
    """规整证据列表：去空、去重、限长，保持原有顺序。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        items: list[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        raise ModelOutputError("evidence 必须是字符串数组")

    evidence: list[str] = []
    for item in items:
        if item is None:
            continue
        if not isinstance(item, str):
            item = str(item)
        text = item.strip()
        if not text or text in evidence:
            continue
        evidence.append(text)
        if len(evidence) >= max(1, limit):
            break
    return evidence


def _iso_timestamp(value: datetime | str | None) -> str:
    """统一成 ISO 8601 字符串，精度到秒。

    约定：本函数把时间**截断到秒**（``timespec="seconds"``），不保留微秒。
    PR #118 的编排入口已知晓这一点，按"解析后时刻比较、不足一秒视为同级"适配，
    因此两侧不需要对齐微秒。若将来要求亚秒精度，改这里并同步编排入口。
    """
    if value is None:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value)


def _build_result(
    *,
    student_id: str,
    timestamp: str,
    status: str,
    label: str | None,
    description: str,
    evidence: list[str],
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict:
    """按统一协议组装结果。error 时附加 ``error`` 字段，不改必填字段结构。"""
    result: dict = {
        "dimension": EMOTION_DIMENSION,
        "student_id": student_id,
        "timestamp": timestamp,
        "status": status,
        "analysis": {"emotion_label": label, "description": description},
        "evidence": evidence,
    }
    if status == STATUS_ERROR:
        result["error"] = {
            "code": error_code or "invalid_model_output",
            "message": error_message or description,
        }
    return result


# ---------------------------------------------------------------- 对外入口


def analyze_emotional_multimodal(
    student_id: str,
    frames: Sequence[Any],
    *,
    client: CompleteJsonClient,
    timestamp: datetime | str | None = None,
    discussion_context: str | None = None,
    max_evidence: int = MAX_EVIDENCE,
    max_frames: int = MAX_FRAMES,
) -> dict:
    """分析一名学生在一段视频切片中的情绪表现。

    参数
    ----
    student_id:
        学生唯一标识，写进结果；不做任何格式假设。
    frames:
        画面帧序列，元素可以是图片字节（JPEG/PNG）、文件路径或 numpy 数组。
        为空表示没有可用画面，返回 ``status="no_input"``。
    client:
        公共封装 ``ModelClient``（必填）。配置缺失、模型名错误、图片超限等
        都由它抛 ``ModelError``，本函数统一转成 ``status="error"``。
    timestamp:
        分析时间，``datetime`` 或 ISO 字符串；不传则用当前时间。
    discussion_context:
        可选讨论上下文，只帮助模型理解场景，不作为情绪依据。
    max_evidence:
        证据条数上限。
    max_frames:
        送模型的帧数上限，超出则等间隔抽样。硬上限还受
        ``ModelConfig.max_images`` 约束，超过会拿到 ``unsupported_images``。

    返回
    ----
    dict：``dimension/student_id/timestamp/status/analysis/evidence`` 六个必填
    字段。``status="error"`` 时额外带一个 ``error`` 字段说明原因。
    本函数不抛异常——调用方按 status 分支处理即可。

    设计取舍
    --------
    - 标签不在九类内、或非 neutral 却给不出证据，都判为 error 而不是降级成
      neutral：任务文档要求"不出现无依据的推断"，降级会把无依据结果伪装成
      有结论，比直接失败更危险。
    - 模型调用异常不向外抛，避免一条失败的分析打断整条视频链路。
    """
    if not isinstance(student_id, str) or not student_id.strip():
        raise ValueError("student_id 必须是非空字符串")

    resolved_timestamp = _iso_timestamp(timestamp)
    normalized_student = student_id.strip()

    # ---- 1. 准备画面
    try:
        prepared = _subsample(list(frames or []), max_frames)
        data_urls = [_to_data_url(frame) for frame in prepared]
    except (OSError, TypeError, ValueError, ImportError):
        return _build_result(
            student_id=normalized_student,
            timestamp=resolved_timestamp,
            status=STATUS_ERROR,
            label=None,
            description="画面预处理失败",
            evidence=[],
            error_code="invalid_frame",
            error_message="画面预处理失败",
        )

    if not data_urls:
        return _build_result(
            student_id=normalized_student,
            timestamp=resolved_timestamp,
            status=STATUS_NO_INPUT,
            label=None,
            description="没有可用画面帧，未发起分析",
            evidence=[],
        )

    # ---- 2. 调模型
    user_prompt = build_user_prompt(
        student_id=normalized_student,
        timestamp=resolved_timestamp,
        frame_count=len(data_urls),
        discussion_context=discussion_context,
    )

    try:
        payload = client.complete_json(
            SYSTEM_PROMPT,
            user_prompt,
            images=tuple(data_urls),
            required_fields=OUTPUT_FIELDS,
        )
    except Exception as exc:  # noqa: BLE001 —— 任何调用失败都归为 error，不外抛
        code = getattr(exc, "code", None)
        if code not in (
            "timeout",
            "connection_error",
            "server_error",
            "request_rejected",
            "rate_limited",
            "invalid_json",
            "invalid_config",
            "invalid_input",
            "unsupported_images",
            "missing_api_key",
            "invalid_image",
            "invalid_response",
            "empty_output",
            "refused",
            "truncated_output",
            "invalid_output",
        ):
            code = "model_call_failed"
        message = (
            "连接超时"
            if code == "timeout" or isinstance(exc, TimeoutError) or str(exc) == "连接超时"
            else "模型调用失败"
        )
        return _build_result(
            student_id=normalized_student,
            timestamp=resolved_timestamp,
            status=STATUS_ERROR,
            label=None,
            description=message,
            evidence=[],
            error_code=code,
            error_message=message,
        )

    # ---- 3. 解析与校验
    if not isinstance(payload, dict):
        message = "模型返回的不是 JSON 对象"
        return _build_result(
            student_id=normalized_student,
            timestamp=resolved_timestamp,
            status=STATUS_ERROR,
            label=None,
            description=message,
            evidence=[],
            error_code="invalid_model_output",
            error_message=message,
        )

    try:
        label = _coerce_label(payload.get("emotion_label"))

        description = payload.get("description")
        description = description.strip() if isinstance(description, str) else ""

        if not description:
            raise ModelOutputError("缺少情感描述", code="invalid_description")
        evidence = _normalize_evidence(payload.get("evidence"), max_evidence)

        if label != "neutral" and not evidence:
            raise ModelOutputError("非 neutral 结论未提供可观察证据", code="missing_evidence")
    except ModelOutputError as exc:
        return _build_result(
            student_id=normalized_student,
            timestamp=resolved_timestamp,
            status=STATUS_ERROR,
            label=None,
            description=str(exc),
            evidence=[],
            error_code=exc.code,
            error_message=str(exc),
        )

    return _build_result(
        student_id=normalized_student,
        timestamp=resolved_timestamp,
        status=STATUS_SUCCESS,
        label=label,
        description=description,
        evidence=evidence,
    )


# ---------------------------------------------------------------- 落库适配


def to_legacy_label(label: str | None) -> str | None:
    """把九类标签映射到第二阶段九类的旧词表。

    有损，见 ``LEGACY_LABEL_MAP``。仅在没有扩展 ``KNOWN_EMOTIONS`` 时使用；
    扩展之后应当直接写九类标签，不要再调本函数。
    """
    if label is None:
        return None
    return LEGACY_LABEL_MAP.get(label, "neutral")


def to_emotion_log_fields(
    result: dict,
    *,
    body_action: str | None = None,
    video_start_time: float | None = None,
    keep_extended_labels: bool = False,
) -> dict | None:
    """把一次分析结果转成 ``EmotionLog`` 的字段（**备用路径**）。

    返回 ``None`` 表示这条结果不该入库（分析失败或没有输入）。

    为什么要标"备用"
    ----------------
    团队已定的架构是"定性结果由模型输出、量化指标沿用 GCA 文本分析"，
    两条轨道独立。定性结果**不应写进 ``EmotionLog``**：一写就和量化轨道耦合，
    而且 ``gca_engine/engagement/emotional.py`` 的 ``KNOWN_EMOTIONS`` 只认
    9 个旧标签，会把 interest/frustration/boredom/anxiety/enjoyment 整条丢弃。
    本函数只在团队临时需要"让旧统计能看到"时使用。

    三点和旧链路不同，都是有意的：

    - ``intensity`` 不再硬编码 0.8。多模态分析没有校准过的强度值，编一个数字
      会污染下游统计，这里给 ``None``。
    - ``video_start_time`` 由调用方显式传入（通常取首帧的切片内相对秒数），
      不传就不写这个字段。旧链路这个字段从来没被赋值，永远是默认 0。
    - ``emotion_type`` 里的行为部分仍拼成 ``"标签|行为"``，与现有链路保持一致，
      否则 ``normalize_emotion_label`` 之后的读取方会读不到行为。

    ``keep_extended_labels=True`` 时保留九类标签原值，适用于团队已经把九类
    扩进 ``KNOWN_EMOTIONS`` 的情况；否则按旧词表映射。
    """
    if not isinstance(result, dict):
        raise TypeError("result 必须是 dict")
    if result.get("status") != STATUS_SUCCESS:
        return None

    analysis = result.get("analysis") or {}
    raw_label = analysis.get("emotion_label")
    if not raw_label:
        return None

    label = raw_label if keep_extended_labels else to_legacy_label(raw_label)

    fields: dict = {
        "emotion_type": f"{label}|{body_action}" if body_action else label,
        "intensity": None,
    }
    if video_start_time is not None:
        fields["video_start_time"] = float(video_start_time)
    return fields
