#!/usr/bin/env python
"""在真实课堂采集样本上跑一遍情感维度分析，产出可复现的测试记录。

用途
----
``tests_safe/gca/multimodal/test_emotional.py`` 用假客户端验证逻辑，不联网。
本脚本用**真实课堂图像**跑真调用，生成交付要求的"测试记录、模型输出、
错误案例"。它不参与业务逻辑，只是测试工具。

素材布局
--------
脚本假定素材按 ``<root>/<meeting>/<user>/*.jpg`` 组织，文件名是时间戳：

    C:\\Users\\admin\\Desktop\\algo\\meeting\\
        meeting_117\\user_52\\20261115_192050_510101.jpg
        ...

每个 (meeting, user) 视为一名学生的一段视频切片，按文件名顺序等间隔抽
``--per-user`` 帧送模型。

⚠️ 素材含真实学生人脸，**不要把图片提交进仓库**。本脚本只读不复制，
输出目录里的 JSON 记录文件名与哈希，不内嵌图片。

调用路径
--------
优先用公共封装 ``multimodal/client.py``（陈虹宇，PR #114）。若当前环境
没装 ``openai``，自动回退到标准库 ``urllib`` 实现同一个调用，并在每条
结果里标注 ``via``，避免把两种路径的结果混为一谈。

用法
----
    python tools/run_emotional_samples.py --root "C:\\...\\meeting" --out out/
    python tools/run_emotional_samples.py --per-user 3 --max-images 4
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: 允许的图片扩展名
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}

#: 单张图片大小上限（字节）。超过的多半是原始大图，先缩放再送更省额度。
MAX_IMAGE_BYTES = 4 * 1024 * 1024


def load_env_file(path: Path) -> list[str]:
    """把 .env 读进 os.environ（不覆盖已有进程变量）。返回生效的键名。"""
    if not path.is_file():
        return []
    loaded: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.split("#", 1)[0].strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def discover(root: Path, per_user: int) -> list[dict]:
    """扫描素材目录，为每个 (meeting, user) 选等间隔的若干帧。"""
    samples: list[dict] = []
    for meeting_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        for user_dir in sorted(path for path in meeting_dir.iterdir() if path.is_dir()):
            frames = sorted(
                path
                for path in user_dir.iterdir()
                if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
            )
            if not frames:
                continue
            picked = _evenly_spaced(frames, per_user)
            samples.append(
                {
                    "meeting": meeting_dir.name,
                    "user": user_dir.name,
                    "student_id": f"{meeting_dir.name}/{user_dir.name}",
                    "total_frames": len(frames),
                    "frames": picked,
                }
            )
    return samples


def _evenly_spaced(items: list[Path], count: int) -> list[Path]:
    """等间隔取 count 个，始终包含首尾。"""
    if count <= 0 or len(items) <= count:
        return list(items)
    if count == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (count - 1)
    indices = sorted({round(index * step) for index in range(count)})
    return [items[index] for index in indices]


def _file_digest(path: Path) -> str:
    """只算前 64KB 的摘要，够用来标识样本，不必整文件读取。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        digest.update(handle.read(65536))
    return digest.hexdigest()[:16]


class FallbackError(Exception):
    """与公共封装 ``ModelError`` 同形的异常（携带 code）。"""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code if not detail else f"{code}: {detail}")
        self.code = code


class UrllibJsonClient:
    """标准库实现的 OpenAI 兼容 JSON 调用，仅作 ``client.py`` 不可用时的兜底。

    只实现本脚本需要的能力：一次 ``chat/completions``，返回 dict。
    错误码刻意与公共封装对齐（timeout / connection_error / rate_limited /
    server_error / request_rejected / empty_output / invalid_json）。
    """

    def __init__(self, model: str, base_url: str, api_key: str, timeout: float = 60.0):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def complete_json(self, system, text, *, images=(), required_fields=()):
        content: list[dict] = [{"type": "text", "text": text}]
        for image in images:
            content.append({"type": "image_url", "image_url": {"url": image}})
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "temperature": 0.0,
        }
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise FallbackError(
                "rate_limited" if exc.code == 429 else "request_rejected", detail
            ) from None
        except TimeoutError:
            raise FallbackError("timeout") from None
        except OSError:
            raise FallbackError("connection_error") from None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise FallbackError("invalid_response") from None

        choices = data.get("choices") or []
        if not choices:
            raise FallbackError("empty_output")
        output = (choices[0].get("message") or {}).get("content")
        if not isinstance(output, str) or not output.strip():
            raise FallbackError("empty_output")

        output = output.strip()
        if output.startswith(("```json\n", "```\n")) and output.endswith("```"):
            output = output.split("\n", 1)[1][:-3].strip()
        try:
            result = json.loads(output)
        except (ValueError, RecursionError):
            raise FallbackError("invalid_json") from None
        if not isinstance(result, dict):
            raise FallbackError("invalid_output")
        missing = [field for field in required_fields if field not in result]
        if missing:
            raise FallbackError("invalid_output", f"缺少字段 {missing}")
        self.last_usage = data.get("usage") or {}
        return result


def build_client(args) -> tuple[object, str]:
    """构造客户端。返回 (client, 实际走的实现名)。"""
    try:
        from gca_engine.engagement.multimodal.client import ModelClient
        from gca_engine.engagement.multimodal.prompts.emotional import build_model_config
    except ImportError as exc:
        if not args.allow_fallback:
            raise SystemExit(
                "无法导入公共封装（缺 openai？）："
                f"{exc}\n加 --allow-fallback 可用标准库兜底，但记录里会标注 via=urllib。"
            ) from None
        key = os.environ.get(args.api_key_env, "").strip()
        if not key:
            raise SystemExit(f"环境变量 {args.api_key_env} 为空，无法调用。")
        client = UrllibJsonClient(
            model=os.environ.get(args.model_env, args.model).strip() or args.model,
            base_url=os.environ.get(args.base_url_env, "").strip(),
            api_key=key,
            timeout=args.timeout,
        )
        return client, "urllib-fallback"

    config = build_model_config(
        model_env=args.model_env,
        base_url_env=args.base_url_env,
        api_key_env=args.api_key_env,
        max_images=args.max_images,
        timeout=args.timeout,
    )
    return ModelClient(config), "client"


def _usage_of(client) -> dict:
    usage = getattr(client, "last_usage", None)
    return usage if isinstance(usage, dict) else {}


def run(args) -> dict:
    import sys

    sys.path.insert(0, str(PROJECT_ROOT))
    from gca_engine.engagement.multimodal.emotional import analyze_emotional_multimodal

    loaded = load_env_file(Path(args.env_file))
    root = Path(args.root)
    if not root.is_dir():
        raise SystemExit(f"素材目录不存在：{root}")

    client, via = build_client(args)
    samples = discover(root, args.per_user)
    if args.limit:
        samples = samples[: args.limit]

    records: list[dict] = []
    for index, sample in enumerate(samples, start=1):
        missing = [p for p in sample["frames"] if p.stat().st_size > MAX_IMAGE_BYTES]
        if missing:
            print(f"[WARN] {sample['student_id']} 有超大图片，已跳过：{missing}")

        started = time.time()
        result = analyze_emotional_multimodal(
            sample["student_id"],
            [str(path) for path in sample["frames"]],
            client=client,
            max_frames=args.max_images,
        )
        elapsed = round(time.time() - started, 2)

        analysis = result.get("analysis") or {}
        label = analysis.get("emotion_label")
        head = f"[{index}/{len(samples)}] {sample['student_id']:<24}"
        print(
            f"{head} status={result['status']:<9} label={str(label):<12} "
            f"evidence={len(result.get('evidence') or [])} {elapsed}s"
        )

        records.append(
            {
                "student_id": sample["student_id"],
                "meeting": sample["meeting"],
                "user": sample["user"],
                "total_frames": sample["total_frames"],
                "frames_used": [path.name for path in sample["frames"]],
                "frame_digests": [_file_digest(path) for path in sample["frames"]],
                "frame_bytes": [path.stat().st_size for path in sample["frames"]],
                "elapsed_seconds": elapsed,
                "via": via,
                "usage": _usage_of(client),
                "result": result,
            }
        )

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "root": str(root),
        "model": os.environ.get(args.model_env, args.model),
        "via": via,
        "env_keys_loaded": loaded,
        "per_user": args.per_user,
        "max_images": args.max_images,
        "records": records,
    }


def _summarize(payload: dict) -> str:
    """生成便于粘贴进报告的文字摘要。"""
    records = payload["records"]
    total = len(records)
    ok = [r for r in records if r["result"]["status"] == "success"]
    no_input = [r for r in records if r["result"]["status"] == "no_input"]
    failed = [r for r in records if r["result"]["status"] == "error"]

    counts: dict[str, int] = {}
    for record in ok:
        label = record["result"]["analysis"]["emotion_label"]
        counts[label] = counts.get(label, 0) + 1

    total_tokens = sum(
        int((r["usage"] or {}).get("total_tokens") or 0) for r in records
    )

    lines = [
        f"- 样本组数：{total}（每组一名学生、若干帧）",
        f"- 成功：{len(ok)}　无输入：{len(no_input)}　失败：{len(failed)}",
        f"- 调用路径：{payload['via']}　模型：{payload['model']}",
        f"- 累计 token：{total_tokens}",
        "- 标签分布：" + ("、".join(f"{k}×{v}" for k, v in sorted(counts.items())) or "无"),
        "- 有证据比例："
        + (
            f"{sum(1 for r in ok if r['result']['evidence'])}/{len(ok)}"
            if ok
            else "0/0"
        ),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在真实课堂样本上跑情感维度分析")
    parser.add_argument("--root", required=True, help="素材根目录（内含 meeting_*/user_*）")
    parser.add_argument("--out", default="out/emotional_samples", help="输出目录")
    parser.add_argument("--per-user", type=int, default=3, help="每名学生抽几帧")
    parser.add_argument("--max-images", type=int, default=4, help="单次调用图片上限")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 组（调试用）")
    parser.add_argument("--env-file", default=str(PROJECT_ROOT / ".env"))
    parser.add_argument("--model-env", default="GCA_EMOTIONAL_MODEL")
    parser.add_argument("--base-url-env", default="GCA_MODEL_BASE_URL")
    parser.add_argument("--api-key-env", default="GCA_MODEL_API_KEY")
    parser.add_argument("--model", default="qwen3.8-omni-flash", help="模型名兜底值")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="公共封装不可用（缺 openai）时用标准库兜底",
    )
    args = parser.parse_args(argv)

    payload = run(args)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "results.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    summary = _summarize(payload)
    (out_dir / "summary.md").write_text(summary + "\n", encoding="utf-8")
    print("\n" + summary)
    print(f"\n结果已写入：{json_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
