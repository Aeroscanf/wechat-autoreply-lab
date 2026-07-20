"""Domain types and policy primitives for conservative automatic replies.

This module is deliberately independent of UI automation, persistence, and
cloud-model clients.  It defines the small, stable contract shared by those
layers.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

DEFAULT_GENERIC_REPLY = "已收到您的消息，稍后回复。"


def _required_text(value: object, field_name: str) -> str:
    """Return a stripped non-empty string or raise a useful configuration error."""

    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    return normalized


def _optional_identifier(value: object, field_name: str) -> str | None:
    """Normalize optional identifiers, treating blank UI values as unavailable."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    normalized = value.strip()
    return normalized or None


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """A message observed in a conversation.

    ``conversation`` is the stable local conversation identifier used for the
    allowlist.  For the initial desktop integration this is normally the exact
    conversation title supplied by the adapter.
    """

    conversation: str
    text: str
    sender: str | None = None
    message_id: str | None = None
    received_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "conversation", _required_text(self.conversation, "conversation"))
        if not isinstance(self.text, str):
            raise TypeError("text must be a string")
        object.__setattr__(self, "sender", _optional_identifier(self.sender, "sender"))
        object.__setattr__(self, "message_id", _optional_identifier(self.message_id, "message_id"))
        if not isinstance(self.received_at, datetime):
            raise TypeError("received_at must be a datetime")

    @property
    def conversation_id(self) -> str:
        """Alias for integrations that use an explicit identifier name."""

        return self.conversation

    @property
    def content(self) -> str:
        """Alias for integrations that use content rather than text."""

        return self.text


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    """A reply ready for an adapter to deliver to a single conversation."""

    conversation: str
    text: str
    in_reply_to: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "conversation", _required_text(self.conversation, "conversation"))
        object.__setattr__(self, "text", _required_text(self.text, "text"))
        object.__setattr__(
            self, "in_reply_to", _optional_identifier(self.in_reply_to, "in_reply_to")
        )

    @property
    def conversation_id(self) -> str:
        """Alias for integrations that use an explicit identifier name."""

        return self.conversation

    @property
    def content(self) -> str:
        """Alias for integrations that use content rather than text."""

        return self.text


@dataclass(frozen=True, slots=True)
class Rule:
    """A literal keyword rule with an optional conversation restriction.

    A rule matches when any configured keyword appears in the incoming text,
    case-insensitively.  The engine first filters to allowlisted conversations,
    then uses the highest-priority matching rule; ties retain declaration order.
    """

    name: str
    keywords: Iterable[str] | str
    reply_text: str
    priority: int = 0
    conversation_ids: Iterable[str] | str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _required_text(self.name, "name"))
        object.__setattr__(self, "reply_text", _required_text(self.reply_text, "reply_text"))
        if not isinstance(self.priority, int) or isinstance(self.priority, bool):
            raise TypeError("priority must be an integer")

        raw_keywords: Iterable[str] = (
            (self.keywords,) if isinstance(self.keywords, str) else self.keywords
        )
        try:
            normalized_keywords = tuple(
                _required_text(keyword, "keyword") for keyword in raw_keywords
            )
        except TypeError as error:
            raise TypeError("keywords must be a string or an iterable of strings") from error
        if not normalized_keywords:
            raise ValueError("keywords must contain at least one non-empty keyword")
        object.__setattr__(self, "keywords", normalized_keywords)

        if self.conversation_ids is None:
            return
        raw_conversations: Iterable[str]
        if isinstance(self.conversation_ids, str):
            raw_conversations = (self.conversation_ids,)
        else:
            raw_conversations = self.conversation_ids
        try:
            normalized_conversations = frozenset(
                _required_text(conversation, "conversation_id")
                for conversation in raw_conversations
            )
        except TypeError as error:
            raise TypeError(
                "conversation_ids must be a string or an iterable of strings"
            ) from error
        object.__setattr__(self, "conversation_ids", normalized_conversations)

    def matches(self, message: InboundMessage) -> bool:
        """Return whether this rule applies to ``message``.

        Matching is deliberately literal and case-insensitive; no regexes or
        templates are evaluated from configuration.
        """

        if self.conversation_ids is not None and message.conversation not in self.conversation_ids:
            return False
        normalized_text = message.text.casefold()
        return any(keyword.casefold() in normalized_text for keyword in self.keywords)


@runtime_checkable
class FallbackResponder(Protocol):
    """Interface for an optional generic reply provider.

    Implementations may return ``None`` to intentionally suppress a reply.
    Exceptions are handled as a fail-closed decision by :class:`ReplyEngine`.
    """

    def reply_for(self, message: InboundMessage) -> str | None:
        """Produce one conservative reply for an unmatched inbound message."""


@dataclass(frozen=True, slots=True)
class GenericFallback:
    """The local generic reply used when no keyword rule matches."""

    reply_text: str = DEFAULT_GENERIC_REPLY

    def __post_init__(self) -> None:
        object.__setattr__(self, "reply_text", _required_text(self.reply_text, "reply_text"))

    def reply_for(self, message: InboundMessage) -> str:
        """Return a fixed acknowledgement without making claims about the request."""

        return self.reply_text


class ReplyAction(StrEnum):
    """The only two outcomes a reply policy may produce."""

    REPLY = "reply"
    IGNORE = "ignore"


@dataclass(frozen=True, slots=True)
class ReplyDecision:
    """The result of applying reply policy to one inbound message."""

    action: ReplyAction
    reason: str
    outbound_message: OutboundMessage | None = None
    matched_rule: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action, ReplyAction):
            raise TypeError("action must be a ReplyAction")
        object.__setattr__(self, "reason", _required_text(self.reason, "reason"))
        if self.action is ReplyAction.REPLY and self.outbound_message is None:
            raise ValueError("a reply decision requires an outbound_message")
        if self.action is ReplyAction.IGNORE and self.outbound_message is not None:
            raise ValueError("an ignore decision must not include an outbound_message")
        object.__setattr__(
            self, "matched_rule", _optional_identifier(self.matched_rule, "matched_rule")
        )

    @property
    def should_reply(self) -> bool:
        """Whether an adapter may attempt to deliver ``outbound_message``."""

        return self.action is ReplyAction.REPLY

    @property
    def outbound(self) -> OutboundMessage | None:
        """Short alias for ``outbound_message``."""

        return self.outbound_message

    @property
    def reply(self) -> OutboundMessage | None:
        """Compatibility alias for the outbound reply, when one is allowed."""

        return self.outbound_message


__all__ = [
    "DEFAULT_GENERIC_REPLY",
    "FallbackResponder",
    "GenericFallback",
    "InboundMessage",
    "OutboundMessage",
    "ReplyAction",
    "ReplyDecision",
    "Rule",
]
