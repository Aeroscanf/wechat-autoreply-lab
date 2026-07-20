"""Deterministic in-memory adapter for local development and tests."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

from wechat_autoreply.domain.models import InboundMessage, OutboundMessage


class InMemoryChatAdapter:
    """A test adapter that never contacts WeChat or a desktop application."""

    def __init__(self, inbound: Sequence[InboundMessage] | None = None) -> None:
        self._inbound: deque[InboundMessage] = deque(inbound or ())
        self.sent: list[OutboundMessage] = []
        self.dry_run_attempts: list[OutboundMessage] = []

    def queue(self, message: InboundMessage) -> None:
        self._inbound.append(message)

    def poll_unread(self) -> Sequence[InboundMessage]:
        messages = tuple(self._inbound)
        self._inbound.clear()
        return messages

    def send(self, message: OutboundMessage, *, dry_run: bool) -> bool:
        if dry_run:
            self.dry_run_attempts.append(message)
        else:
            self.sent.append(message)
        return True
