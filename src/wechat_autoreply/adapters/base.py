"""Transport boundary for inbound and outbound chat operations."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from wechat_autoreply.domain.models import InboundMessage, OutboundMessage


class ChatAdapter(Protocol):
    """Read unread messages and send a single reply through a chat client.

    Implementations must not generate responses themselves.  In particular,
    adapters should fail closed when the underlying client is unavailable.
    """

    def poll_unread(self) -> Sequence[InboundMessage]:
        """Return newly observed messages without acknowledging side effects."""

    def send(self, message: OutboundMessage, *, dry_run: bool) -> bool:
        """Send one reply and return whether the underlying action succeeded."""
