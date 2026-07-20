"""Focused behavior tests for the allowlist-first reply policy."""

from __future__ import annotations

import unittest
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


class ReplyEngineTests(unittest.TestCase):
    def test_unwhitelisted_conversation_is_ignored_without_fallback(self) -> None:
        fallback = RecordingFallback()
        engine = ReplyEngine(whitelist={"team"}, fallback=fallback)

        decision = engine.decide(inbound("outside", "hello"), now=NOW)

        self.assertEqual(decision.action, ReplyAction.IGNORE)
        self.assertEqual(decision.reason, "conversation_not_whitelisted")
        self.assertFalse(decision.should_reply)
        self.assertEqual(fallback.messages, [])

    def test_highest_priority_matching_rule_wins(self) -> None:
        engine = ReplyEngine(
            whitelist={"team"},
            rules=(
                Rule("general", ("hello",), "general reply", priority=1),
                Rule("urgent", ("hello", "urgent"), "urgent reply", priority=10),
            ),
        )

        decision = engine.decide(inbound("team", "Hello, this is urgent"), now=NOW)

        self.assertTrue(decision.should_reply)
        self.assertEqual(decision.reason, "rule_matched")
        self.assertEqual(decision.matched_rule, "urgent")
        self.assertEqual(decision.outbound_message.text, "urgent reply")

    def test_equal_rule_priority_keeps_declaration_order(self) -> None:
        engine = ReplyEngine(
            whitelist={"team"},
            rules=(
                Rule("first", "help", "first reply", priority=5),
                Rule("second", "help", "second reply", priority=5),
            ),
        )

        decision = engine.decide(inbound("team", "please help"), now=NOW)

        self.assertEqual(decision.matched_rule, "first")
        self.assertEqual(decision.outbound_message.text, "first reply")

    def test_rule_conversation_restriction_is_respected(self) -> None:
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

        self.assertEqual(decision.reason, "generic_fallback")
        self.assertEqual(decision.outbound_message.text, "fallback reply")

    def test_cooldown_is_scoped_to_each_conversation(self) -> None:
        engine = ReplyEngine(
            whitelist={"team", "vip"},
            cooldown=timedelta(seconds=60),
            fallback=lambda message: f"reply to {message.conversation}",
        )

        first = engine.decide(inbound("team", "one"), now=NOW)
        blocked = engine.decide(inbound("team", "two"), now=NOW + timedelta(seconds=59))
        other_conversation = engine.decide(inbound("vip", "three"), now=NOW + timedelta(seconds=59))
        after_cooldown = engine.decide(inbound("team", "four"), now=NOW + timedelta(seconds=60))

        self.assertTrue(first.should_reply)
        self.assertEqual(blocked.reason, "cooldown_active")
        self.assertTrue(other_conversation.should_reply)
        self.assertTrue(after_cooldown.should_reply)

    def test_default_generic_fallback_is_used_for_unmatched_message(self) -> None:
        engine = ReplyEngine(whitelist={"team"})

        decision = engine.decide(inbound("team", "unmatched question", message_id="m-1"), now=NOW)

        self.assertTrue(decision.should_reply)
        self.assertEqual(decision.reason, "generic_fallback")
        self.assertEqual(decision.outbound_message.text, DEFAULT_GENERIC_REPLY)
        self.assertEqual(decision.outbound_message.in_reply_to, "m-1")

    def test_fallback_failure_fails_closed(self) -> None:
        def broken_fallback(message: InboundMessage) -> str:
            raise RuntimeError("service unavailable")

        engine = ReplyEngine(whitelist={"team"}, fallback=broken_fallback)

        decision = engine.decide(inbound("team", "help"), now=NOW)

        self.assertFalse(decision.should_reply)
        self.assertEqual(decision.reason, "fallback_error")
        self.assertIsNone(decision.outbound_message)


if __name__ == "__main__":
    unittest.main()
