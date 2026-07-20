"""Allowlist-first deterministic reply policy.

The engine owns only in-memory cooldown state.  It does not send messages,
persist data, or contact a model provider; callers must pass the returned
``OutboundMessage`` to a transport only after any required safety checks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from threading import RLock

from wechat_autoreply.domain.models import (
    FallbackResponder,
    GenericFallback,
    InboundMessage,
    OutboundMessage,
    ReplyAction,
    ReplyDecision,
    Rule,
)

Fallback = FallbackResponder | Callable[[InboundMessage], str | None]


def _normalize_allowlist(values: Iterable[str] | str | None) -> frozenset[str]:
    """Normalize allowlist input while rejecting a configuration that matches blank IDs."""

    if values is None:
        return frozenset()
    raw_values: Iterable[str] = (values,) if isinstance(values, str) else values
    try:
        normalized = frozenset(
            value.strip() if isinstance(value, str) else _raise_non_string_allowlist()
            for value in raw_values
        )
    except TypeError as error:
        raise TypeError("whitelist must be a string or an iterable of strings") from error
    if "" in normalized:
        raise ValueError("whitelist must not contain blank conversation IDs")
    return normalized


def _raise_non_string_allowlist() -> str:
    raise TypeError("whitelist entries must be strings")


def _as_utc(value: datetime) -> datetime:
    """Make cooldown comparisons safe for either naive or aware caller clocks."""

    if not isinstance(value, datetime):
        raise TypeError("now must be a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ReplyEngine:
    """Decide whether a single inbound message should receive an auto-reply.

    The allowlist is checked before rules or fallback code.  A reply decision
    reserves the per-conversation cooldown immediately, which favors avoiding
    duplicate sends if a caller retries policy evaluation after a transport
    failure.
    """

    def __init__(
        self,
        *,
        whitelist: Iterable[str] | str | None = None,
        rules: Iterable[Rule] = (),
        cooldown: timedelta = timedelta(seconds=60),
        fallback: Fallback | None = None,
    ) -> None:
        if not isinstance(cooldown, timedelta):
            raise TypeError("cooldown must be a timedelta")
        if cooldown < timedelta(0):
            raise ValueError("cooldown must not be negative")

        self._whitelist = _normalize_allowlist(whitelist)
        try:
            declared_rules = tuple(rules)
        except TypeError as error:
            raise TypeError("rules must be an iterable of Rule instances") from error
        if not all(isinstance(rule, Rule) for rule in declared_rules):
            raise TypeError("rules must contain only Rule instances")
        # ``sorted`` is stable, so equal priorities retain the supplied order.
        self._rules = tuple(sorted(declared_rules, key=lambda rule: -rule.priority))
        self._cooldown = cooldown
        self._fallback: Fallback = fallback if fallback is not None else GenericFallback()
        self._last_reply_at: dict[str, datetime] = {}
        self._lock = RLock()

    @property
    def whitelist(self) -> frozenset[str]:
        """The exact conversations currently eligible for automatic replies."""

        return self._whitelist

    @property
    def rules(self) -> tuple[Rule, ...]:
        """Rules in the order in which the engine evaluates them."""

        return self._rules

    @property
    def cooldown(self) -> timedelta:
        """Minimum time between reply decisions in the same conversation."""

        return self._cooldown

    def decide(self, message: InboundMessage, *, now: datetime | None = None) -> ReplyDecision:
        """Return the safe reply decision for ``message`` at ``now``.

        ``now`` is optional and is primarily intended for deterministic tests;
        when omitted, the current UTC time is used.  Rules are evaluated by
        descending priority after the exact conversation allowlist check.  If
        none match, the configured generic fallback is consulted.  Failures or
        invalid fallback output return an ignore decision rather than sending a
        speculative message.
        """

        if not isinstance(message, InboundMessage):
            raise TypeError("message must be an InboundMessage")
        decision_time = _as_utc(now) if now is not None else datetime.now(UTC)

        with self._lock:
            if message.conversation not in self._whitelist:
                return ReplyDecision(
                    action=ReplyAction.IGNORE,
                    reason="conversation_not_whitelisted",
                )
            if not message.text.strip():
                return ReplyDecision(action=ReplyAction.IGNORE, reason="empty_message")
            if self._is_in_cooldown(message.conversation, decision_time):
                return ReplyDecision(action=ReplyAction.IGNORE, reason="cooldown_active")

            matched_rule = next((rule for rule in self._rules if rule.matches(message)), None)
            if matched_rule is not None:
                return self._reply_decision(
                    message,
                    text=matched_rule.reply_text,
                    reason="rule_matched",
                    matched_rule=matched_rule.name,
                    decision_time=decision_time,
                )

            try:
                fallback_text = self._fallback_reply(message)
            except Exception:
                return ReplyDecision(action=ReplyAction.IGNORE, reason="fallback_error")
            if fallback_text is None:
                return ReplyDecision(action=ReplyAction.IGNORE, reason="fallback_suppressed")
            if not isinstance(fallback_text, str) or not fallback_text.strip():
                return ReplyDecision(action=ReplyAction.IGNORE, reason="fallback_invalid")
            return self._reply_decision(
                message,
                text=fallback_text,
                reason="generic_fallback",
                matched_rule=None,
                decision_time=decision_time,
            )

    def _is_in_cooldown(self, conversation: str, now: datetime) -> bool:
        last_reply = self._last_reply_at.get(conversation)
        return last_reply is not None and now - last_reply < self._cooldown

    def _fallback_reply(self, message: InboundMessage) -> str | None:
        reply_for = getattr(self._fallback, "reply_for", None)
        if callable(reply_for):
            return reply_for(message)
        if callable(self._fallback):
            return self._fallback(message)
        raise TypeError("fallback must implement reply_for(message) or be callable")

    def _reply_decision(
        self,
        message: InboundMessage,
        *,
        text: str,
        reason: str,
        matched_rule: str | None,
        decision_time: datetime,
    ) -> ReplyDecision:
        outbound = OutboundMessage(
            conversation=message.conversation,
            text=text,
            in_reply_to=message.message_id,
        )
        self._last_reply_at[message.conversation] = decision_time
        return ReplyDecision(
            action=ReplyAction.REPLY,
            reason=reason,
            outbound_message=outbound,
            matched_rule=matched_rule,
        )


__all__ = ["Fallback", "ReplyEngine"]
