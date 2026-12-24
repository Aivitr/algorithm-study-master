"""Explicitly run authorized local samples. Only print structural summaries."""

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from gca_engine.engagement.multimodal.analyzer import analyze_multimodal
from gca_engine.engagement.multimodal.behavioral import Frame, analyze_behavioral
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig
from gca_engine.engagement.multimodal.cognitive import analyze_cognitive
from gca_engine.engagement.multimodal.emotional import analyze_emotional_multimodal
from gca_engine.engagement.multimodal.hint_context import with_multimodal_evidence
from gca_engine.engagement.multimodal.protocols import MultimodalResult
from gca_engine.schemas import Utterance


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True, help="Authorized JSON manifest")
    parser.add_argument(
        "--inspect-public", action="store_true", help="Print evidence for public-domain inputs only"
    )
    args = parser.parse_args()
    url = os.environ["GCA_MODEL_BASE_URL"].rstrip("/")
    if not re.fullmatch(r"https://[\w-]+\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1", url):
        parser.error("Expected a Beijing Bailian workspace URL")
    data = json.loads(args.live.read_text(encoding="utf-8-sig"))
    frames = [
        Frame((args.live.parent / f["path"]).read_bytes(), f["time"])
        for f in data.get("frames", [])
    ]
    turns = [
        Utterance("validation", t["speaker"], t["text"], t["seconds"], str(i))
        for i, t in enumerate(data.get("turns", []))
    ]
    if len(frames) > 5 or len(turns) > 20 or not (frames or turns):
        parser.error("Use 1-5 frames and/or 1-20 verified turns")
    student = data["target"]
    now = datetime.now(timezone.utc)

    def call(name, fn):
        model = os.getenv(
            f"GCA_{name.upper()}_MODEL",
            "qwen3.8-flash" if name == "cognitive" else "qwen3.8-omni-flash",
        )
        client = ModelClient(
            ModelConfig(model, url, "GCA_MODEL_API_KEY", max_images=5, timeout=60, max_retries=0)
        )
        start = monotonic()
        try:
            return fn(client)
        finally:
            print(name, model, round(monotonic() - start, 2), flush=True)

    def emotional():
        return call(
            "emotional",
            lambda c: analyze_emotional_multimodal(
                student,
                [f.content for f in frames],
                client=c,
                timestamp=now,
                discussion_context=data.get("context"),
            ),
        )

    def behavioral():
        return call(
            "behavioral",
            lambda c: analyze_behavioral(
                c, student_id=student, timestamp=now, frames=frames, context=data.get("context", "")
            ),
        )

    def cognitive():
        return call(
            "cognitive",
            lambda c: analyze_cognitive(
                meeting_id="validation",
                student_id=student,
                timestamp=now.isoformat(),
                utterances=turns,
                discussion_context=data.get("discussion_context"),
                original_text_by_id={t.utterance_id: t.text for t in turns},
                verified_speaker_by_id={t.utterance_id: t.speaker_id for t in turns},
                client=c,
            ),
        )

    result = analyze_multimodal(
        meeting_id="validation",
        student_id=student,
        timestamp=now,
        emotional=emotional if frames else None,
        behavioral=behavioral if frames else None,
        cognitive=cognitive if turns else None,
    )
    dims = result["dimensions"]
    failed = False
    for name, item in dims.items():
        MultimodalResult.from_dict(item)
        print(name, item["status"], len(item["evidence"]))
        if args.inspect_public:
            print(item["analysis"], item["evidence"])
        expected = bool(turns if name == "cognitive" else frames)
        failed |= item["status"] != ("success" if expected else "no_input")
    candidate = {
        "trigger_reason": "validation",
        "target_type": "student",
        "target_user_id": student,
        "evidence": {"baseline": 1},
    }
    adapted = with_multimodal_evidence(
        candidate, [result], meeting_id="validation", dimensions=tuple(dims)
    )
    selected = adapted["evidence"].get("multimodal", [])
    if (
        selected != [d for d in dims.values() if d["status"] == "success" and d["evidence"]]
        or adapted["evidence"]["baseline"] != 1
    ):
        raise ValueError("Evidence adapter mismatch")
    print("attached", len(selected))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
