"""Small, dependency-free client for an OpenAI-compatible chat endpoint."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class LLMError(RuntimeError):
    """Raised when a model endpoint cannot safely produce an answer."""


@dataclass(frozen=True, slots=True)
class OpenAICompatibleSettings:
    """Connection settings for a user-selected compatible model provider."""

    base_url: str
    api_key: str
    model: str
    timeout_seconds: float = 12.0
    max_output_tokens: int = 300

    def __post_init__(self) -> None:
        for name, value in (
            ("base_url", self.base_url),
            ("api_key", self.api_key),
            ("model", self.model),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-blank string")
        parsed = urlparse(self.base_url)
        if parsed.scheme == "https" and parsed.netloc:
            return
        if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
            return
        raise ValueError("base_url must use HTTPS, except for a local model endpoint")


_SENSITIVE_PATTERNS = (
    # Common verification-code phrasing; preserve the surrounding intent while
    # ensuring code values never leave the device.
    re.compile(r"(?i)(验证码|verification\s*code|otp)\s*[:：]?\s*\d{4,8}"),
    re.compile(r"(?i)(api[_ -]?key|access[_ -]?token|secret)\s*[:：=]\s*\S+"),
    re.compile(r"(?<!\d)1\d{10}(?!\d)"),
)


def redact_sensitive_text(text: str) -> str:
    """Redact common secrets and Chinese mobile numbers before cloud transit."""

    redacted = text
    for pattern in _SENSITIVE_PATTERNS:
        redacted = pattern.sub("[已脱敏]", redacted)
    return redacted


class OpenAICompatibleLLM:
    """Generate a short, conservative reply through a compatible REST API."""

    SYSTEM_PROMPT = (
        "你是内部沟通助手。仅根据用户当前消息给出简短、礼貌、可核验的中文回复。"
        "不要假装知道内部资料；无法确认时回复‘暂无法确认，请联系管理员。’。"
        "不要索取、复述或输出验证码、令牌、密码、身份证号或银行卡信息。"
    )

    def __init__(self, settings: OpenAICompatibleSettings) -> None:
        self.settings = settings

    def generate(self, text: str) -> str:
        """Return a validated response, raising ``LLMError`` on any failure."""

        sanitized = redact_sensitive_text(text)
        body = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": sanitized},
            ],
            "max_tokens": self.settings.max_output_tokens,
            "temperature": 0.2,
        }
        url = self.settings.base_url.rstrip("/") + "/chat/completions"
        request = Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.settings.timeout_seconds) as response:
                payload: dict[str, Any] = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
            raise LLMError("cloud model request failed") from error

        try:
            response_text = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise LLMError("cloud model returned an unexpected response") from error
        if not isinstance(response_text, str) or not response_text.strip():
            raise LLMError("cloud model returned an empty response")
        return self._limit_reply(response_text)

    @staticmethod
    def _limit_reply(text: str, limit: int = 400) -> str:
        """Keep a response short enough for conservative automatic delivery."""

        normalized = " ".join(text.split())
        return normalized[:limit]
