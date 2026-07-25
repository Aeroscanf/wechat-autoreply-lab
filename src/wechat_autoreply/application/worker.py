"""Safe orchestration of polling, policy decisions, persistence, and sending."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from wechat_autoreply.adapters.base import ChatAdapter
from wechat_autoreply.application.llm import redact_sensitive_text
from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.domain.models import InboundMessage, ReplyDecision
from wechat_autoreply.infrastructure.alerts import LocalAlert
from wechat_autoreply.infrastructure.storage import (
    SQLiteStateStore,
    make_dedupe_key,
    stable_hash,
)


@dataclass(frozen=True, slots=True)
class ProcessingResult:
    """Metadata-only result for one observed inbound message."""

    decision: ReplyDecision | None
    outcome: str


class AutoReplyWorker:
    """Run a local worker that fails closed for all external side effects."""

    def __init__(
        self,
        *,
        adapter: ChatAdapter,
        reply_engine: ReplyEngine,
        store: SQLiteStateStore,
        dry_run: bool = True,
        alert: LocalAlert | None = None,
        send_allowed: Callable[[], bool] | None = None,
        adapter_failed: Callable[[], None] | None = None,
    ) -> None:
        self.adapter = adapter
        self.reply_engine = reply_engine
        self.store = store
        self.dry_run = dry_run
        self.alert = alert or LocalAlert()
        self.send_allowed = send_allowed or (lambda: True)
        self.adapter_failed = adapter_failed or (lambda: None)

    def poll_once(self) -> Sequence[ProcessingResult]:
        """Process newly observed messages exactly once within the retention window."""

        try:
            messages = self.adapter.poll_unread()
        except Exception as error:
            self.adapter_failed()
            self.alert.notify(f"无法读取桌面微信消息：{type(error).__name__}")
            return ()
        return tuple(self.process(message) for message in messages)

    def process(self, message: InboundMessage) -> ProcessingResult:
        """Apply dedupe and policy, then attempt at most one send operation."""

        received_at = _as_aware_utc(message.received_at)
        dedupe_key = make_dedupe_key(
            message.conversation,
            received_at,
            message.text,
            sender=message.sender,
            message_id=message.message_id,
        )
        conversation_hash = stable_hash(message.conversation)
        message_hash = stable_hash(message.text)
        conversation_preview = _audit_preview(message.conversation)
        message_preview = _audit_preview(message.text)

        if not self.store.claim_message(
            dedupe_key,
            conversation_hash=conversation_hash,
            message_hash=message_hash,
            received_at=received_at,
        ):
            self.store.record_audit(
                "inbound_message",
                "duplicate_ignored",
                conversation_hash=conversation_hash,
                message_hash=message_hash,
                conversation_preview=conversation_preview,
                message_preview=message_preview,
            )
            return ProcessingResult(decision=None, outcome="duplicate_ignored")

        decision = self.reply_engine.decide(message, now=received_at)
        if not decision.should_reply:
            self.store.record_audit(
                "inbound_message",
                decision.reason,
                conversation_hash=conversation_hash,
                message_hash=message_hash,
                conversation_preview=conversation_preview,
                message_preview=message_preview,
            )
            if decision.reason == "fallback_error":
                self.alert.notify("云端模型不可用；已按安全策略不发送回复")
            return ProcessingResult(decision=decision, outcome=decision.reason)

        assert decision.outbound_message is not None
        if not self.send_allowed():
            self.store.record_audit(
                "auto_reply",
                "paused_before_send",
                conversation_hash=conversation_hash,
                message_hash=message_hash,
                reason=decision.reason,
                conversation_preview=conversation_preview,
                message_preview=message_preview,
            )
            return ProcessingResult(decision=decision, outcome="paused_before_send")
        try:
            sent = self.adapter.send(decision.outbound_message, dry_run=self.dry_run)
        except Exception as error:
            sent = False
            self.adapter_failed()
            self.alert.notify(f"自动回复发送失败：{type(error).__name__}")

        outcome = "dry_run" if sent and self.dry_run else "sent" if sent else "send_failed"
        self.store.record_audit(
            "auto_reply",
            outcome,
            conversation_hash=conversation_hash,
            message_hash=message_hash,
            reason=decision.reason,
            conversation_preview=conversation_preview,
            message_preview=_audit_preview(decision.outbound_message.text),
        )
        if not sent:
            self.alert.notify("自动回复未发送；请检查微信客户端并保持自动回复暂停")
        return ProcessingResult(decision=decision, outcome=outcome)


def _as_aware_utc(value: datetime) -> datetime:
    """Normalize adapters that report a naive local timestamp to UTC safely."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _audit_preview(value: str, *, limit: int = 160) -> str:
    """Persist a short redacted trace without retaining full chat content."""

    return redact_sensitive_text(" ".join(value.split()))[:limit]
