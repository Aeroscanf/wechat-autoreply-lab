"""Bridge between the reply engine's fallback contract and the cloud client."""

from __future__ import annotations

from wechat_autoreply.application.llm import OpenAICompatibleLLM
from wechat_autoreply.domain.models import InboundMessage


class LLMFallbackResponder:
    """Adapt a configured cloud client to ``ReplyEngine``'s ``reply_for`` API."""

    def __init__(self, client: OpenAICompatibleLLM) -> None:
        self._client = client

    def reply_for(self, message: InboundMessage) -> str:
        return self._client.generate(message.text)
