"""Focused behavior tests for the allowlist-first reply policy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.domain.models import (
    DEFAULT_GENERIC_REPLY,
    InboundMessage,
    ReplyAction,
    Rule,
)

NOW = datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


def inbound(conversation: str, text: str, *, message_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        conversation=conversation,
        text=text,
        message_id=message_id,
        received_at=NOW,
    )


class RecordingFallback:
    def __init__(self, response: str = "generic response") -> None:
        self.response = response
        self.messages: list[InboundMessage] = []

    def reply_for(self, message: InboundMessage) -> str:
        self.messages.append(message)
        return self.response


def test_unwhitelisted_conversation_is_ignored_without_fallback() -> None:
    fallback = RecordingFallback()
    engine = ReplyEngine(whitelist={"team"}, fallback=fallback)

    decision = engine.decide(inbound("outside", "hello"), now=NOW)

    assert decision.action == ReplyAction.IGNORE
    assert decision.reason == "conversation_not_whitelisted"
    assert not decision.should_reply
    assert fallback.messages == []


def test_highest_priority_matching_rule_wins() -> None:
    engine = ReplyEngine(
        whitelist={"team"},
        rules=(
            Rule("general", ("hello",), "general reply", priority=1),
            Rule("urgent", ("hello", "urgent"), "urgent reply", priority=10),
        ),
    )

    decision = engine.decide(inbound("team", "Hello, this is urgent"), now=NOW)

    assert decision.should_reply
    assert decision.reason == "rule_matched"
    assert decision.matched_rule == "urgent"
    assert decision.outbound_message.text == "urgent reply"


def test_equal_rule_priority_keeps_declaration_order() -> None:
    engine = ReplyEngine(
        whitelist={"team"},
        rules=(
            Rule("first", "help", "first reply", priority=5),
            Rule("second", "help", "second reply", priority=5),
        ),
    )

    decision = engine.decide(inbound("team", "please help"), now=NOW)

    assert decision.matched_rule == "first"
    assert decision.outbound_message.text == "first reply"


def test_rule_conversation_restriction_is_respected() -> None:
    engine = ReplyEngine(
        whitelist={"team", "vip"},
        rules=(
            Rule(
                "vip-only",
                "price",
                "VIP reply",
                conversation_ids={"vip"},
            ),
        ),
        fallback=lambda message: "fallback reply",
    )

    decision = engine.decide(inbound("team", "price please"), now=NOW)

    assert decision.reason == "generic_fallback"
    assert decision.outbound_message.text == "fallback reply"


def test_cooldown_is_scoped_to_each_conversation() -> None:
    engine = ReplyEngine(
        whitelist={"team", "vip"},
        cooldown=timedelta(seconds=60),
        fallback=lambda message: f"reply to {message.conversation}",
    )

    first = engine.decide(inbound("team", "one"), now=NOW)
    blocked = engine.decide(inbound("team", "two"), now=NOW + timedelta(seconds=59))
    other_conversation = engine.decide(inbound("vip", "three"), now=NOW + timedelta(seconds=59))
    after_cooldown = engine.decide(inbound("team", "four"), now=NOW + timedelta(seconds=60))

    assert first.should_reply
    assert blocked.reason == "cooldown_active"
    assert other_conversation.should_reply
    assert after_cooldown.should_reply


def test_default_generic_fallback_is_used_for_unmatched_message() -> None:
    engine = ReplyEngine(whitelist={"team"})

    decision = engine.decide(inbound("team", "unmatched question", message_id="m-1"), now=NOW)

    assert decision.should_reply
    assert decision.reason == "generic_fallback"
    assert decision.outbound_message.text == DEFAULT_GENERIC_REPLY
    assert decision.outbound_message.in_reply_to == "m-1"


def test_fallback_failure_fails_closed() -> None:
    def broken_fallback(message: InboundMessage) -> str:
        raise RuntimeError("service unavailable")

    engine = ReplyEngine(whitelist={"team"}, fallback=broken_fallback)

    decision = engine.decide(inbound("team", "help"), now=NOW)

    assert not decision.should_reply
    assert decision.reason == "fallback_error"
    assert decision.outbound_message is None
