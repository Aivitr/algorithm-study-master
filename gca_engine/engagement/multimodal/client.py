"""Shared OpenAI-compatible JSON client for GCA model calls."""

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Any
from urllib.parse import urlsplit

from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, OpenAI
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionContentPartParam,
    ChatCompletionMessageParam,
)


class ModelError(Exception):
    """A model failure with a safe, payload-free error code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ModelConfig:
    model: str
    base_url: str
    api_key_env: str
    max_images: int = 0
    timeout: float = 30.0
    max_retries: int = 2
    max_tokens: int | None = None
    temperature: float | None = None


class ModelClient:
    def __init__(self, config: ModelConfig, *, sdk: OpenAI | None = None):
        self.config = config
        self._sdk = sdk

    def complete_json(
        self,
        system: str,
        text: str,
        *,
        images: Sequence[str] = (),
        required_fields: Sequence[str] = (),
    ) -> dict[str, Any]:
        config = self.config
        try:
            url = urlsplit(config.base_url)
            valid_url = url.scheme in {"http", "https"} and bool(url.hostname)
        except ValueError:
            valid_url = False
        if (
            not config.model.strip()
            or not valid_url
            or not isfinite(config.timeout)
            or config.timeout <= 0
            or not 0 <= config.max_retries <= 3
            or config.max_images < 0
            or (config.max_tokens is not None and config.max_tokens <= 0)
            or (config.temperature is not None and not 0 <= config.temperature <= 2)
        ):
            raise ModelError("invalid_config")
        if not system.strip() or not text.strip():
            raise ModelError("invalid_input")
        if len(images) > config.max_images:
            raise ModelError("unsupported_images")

        content: list[ChatCompletionContentPartParam] = [{"type": "text", "text": text}]
        for image in images:
            if not image.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")):
                raise ModelError("invalid_image")
            content.append({"type": "image_url", "image_url": {"url": image}})
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system},
            {"role": "user", "content": content if images else text},
        ]

        sdk = self._sdk
        if sdk is None:
            key = os.getenv(config.api_key_env, "").strip()
            if not key:
                raise ModelError("missing_api_key")
            sdk = OpenAI(api_key=key, base_url=config.base_url)
        params: dict[str, Any] = {}
        if config.temperature is not None:
            params["temperature"] = config.temperature
        if config.max_tokens is not None:
            params["max_tokens"] = config.max_tokens
        try:
            response = sdk.with_options(
                timeout=config.timeout, max_retries=config.max_retries
            ).chat.completions.create(model=config.model, messages=messages, **params)
        except APITimeoutError:
            raise ModelError("timeout") from None
        except APIConnectionError:
            raise ModelError("connection_error") from None
        except APIStatusError as exc:
            if exc.status_code == 429:
                raise ModelError("rate_limited") from None
            if exc.status_code >= 500:
                raise ModelError("server_error") from None
            raise ModelError("request_rejected") from None
        except (APIError, ValueError):
            raise ModelError("invalid_response") from None
        finally:
            if self._sdk is None:
                sdk.close()

        if not isinstance(response, ChatCompletion):
            raise ModelError("invalid_response")
        if not response.choices:
            raise ModelError("empty_output")
        choice = response.choices[0]
        if choice.finish_reason == "content_filter" or choice.message.refusal:
            raise ModelError("refused")
        if choice.finish_reason == "length":
            raise ModelError("truncated_output")
        output = choice.message.content
        if not isinstance(output, str) or not output.strip():
            raise ModelError("empty_output")
        output = output.strip()
        if output.startswith(("```json\n", "```\n")) and output.endswith("```"):
            output = output.split("\n", 1)[1][:-3].strip()
        try:
            result = json.loads(output)
        except (ValueError, RecursionError):
            raise ModelError("invalid_json") from None
        if not isinstance(result, dict) or any(field not in result for field in required_fields):
            raise ModelError("invalid_output")
        return result
