"""Transport boundary for inbound and outbound chat operations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Protocol

from wechat_autoreply.domain.models import InboundMessage, OutboundMessage


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Privacy-safe description of one adapter backend and its active mode."""

    backend_name: str
    backend_version: str | None
    available: bool
    supports_polling: bool
    supports_callback_listener: bool
    supports_exact_chat: bool
    supports_stable_message_id: bool
    supports_online_probe: bool
    active_mode: str
    wechat_version: str | None = None
    fallback_reason: str | None = None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class ChatAdapter(Protocol):
    """Read unread messages and send a single reply through a chat client.

    Implementations must not generate responses themselves.  In particular,
    adapters should fail closed when the underlying client is unavailable.
    """

    def poll_unread(self) -> Sequence[InboundMessage]:
        """Return newly observed messages without acknowledging side effects."""

    def send(self, message: OutboundMessage, *, dry_run: bool) -> bool:
        """Send one reply and return whether the underlying action succeeded."""

    def capabilities(self) -> AdapterCapabilities:
        """Return backend capabilities without exposing message or contact data."""

    def close(self) -> None:
        """Release backend listeners, UI workers, and other local resources."""
