"""On-demand multimodal classroom analysis."""

from gca_engine.engagement.multimodal.emotional import (
    LEGACY_LABEL_MAP,
    PROTOCOL_FIELDS,
    STATUS_ERROR,
    STATUS_NO_INPUT,
    STATUS_SUCCESS,
    CompleteJsonClient,
    ModelCallError,
    ModelOutputError,
    analyze_emotional_multimodal,
    to_emotion_log_fields,
    to_legacy_label,
)
from gca_engine.engagement.multimodal.prompts.emotional import (
    EMOTION_DIMENSION,
    EMOTION_LABELS,
    EMOTION_LABELS_ZH,
    build_model_config,
)

__all__ = [
    "CompleteJsonClient",
    "EMOTION_DIMENSION",
    "EMOTION_LABELS",
    "EMOTION_LABELS_ZH",
    "LEGACY_LABEL_MAP",
    "PROTOCOL_FIELDS",
    "STATUS_ERROR",
    "STATUS_NO_INPUT",
    "STATUS_SUCCESS",
    "ModelCallError",
    "ModelOutputError",
    "analyze_emotional_multimodal",
    "build_model_config",
    "to_emotion_log_fields",
    "to_legacy_label",
]
