"""Runtime composition and one-cycle execution for the local assistant."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from wechat_autoreply.adapters.base import ChatAdapter
from wechat_autoreply.application.llm import OpenAICompatibleLLM, OpenAICompatibleSettings
from wechat_autoreply.application.model_fallback import LLMFallbackResponder
from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.application.worker import AutoReplyWorker, ProcessingResult
from wechat_autoreply.config import AppSettings, ConfigurationError
from wechat_autoreply.domain.models import GenericFallback, OutboundMessage
from wechat_autoreply.infrastructure.alerts import LocalAlert
from wechat_autoreply.infrastructure.control import RuntimeControl
from wechat_autoreply.infrastructure.credentials import CredentialStore, CredentialStoreError
from wechat_autoreply.infrastructure.scheduler import (
    NotificationExecutionResult,
    run_due_notifications,
)
from wechat_autoreply.infrastructure.storage import SQLiteStateStore


@dataclass(frozen=True, slots=True)
class RuntimeCycleResult:
    """Observable outcome of one safe poll/schedule cycle."""

    paused: bool
    replies: Sequence[ProcessingResult]
    notifications: Sequence[NotificationExecutionResult]


class AutoReplyRuntime:
    """Compose configuration into a worker without exposing a network service."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        adapter: ChatAdapter,
        control: RuntimeControl,
        alert: LocalAlert | None = None,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.settings = settings
        self.adapter = adapter
        self.control = control
        self.alert = alert or LocalAlert()
        self.credential_store = credential_store or CredentialStore()
        self._next_retention_purge_at: datetime | None = None
        self.store = SQLiteStateStore(
            settings.storage.database_path,
            retention_days=settings.storage.audit_retention_days,
        )
        self.reply_engine = ReplyEngine(
            whitelist=settings.reply.whitelist,
            rules=settings.reply.rules,
            cooldown=timedelta(seconds=settings.reply.cooldown_seconds),
            fallback=_build_fallback(settings, credential_store=self.credential_store),
        )
        self.worker = AutoReplyWorker(
            adapter=adapter,
            reply_engine=self.reply_engine,
            store=self.store,
            dry_run=settings.runtime.dry_run,
            alert=self.alert,
            send_allowed=lambda: not self.control.is_paused(),
            adapter_failed=lambda: self.control.set_paused(True),
        )

    def run_once(self) -> RuntimeCycleResult:
        """Run one cycle; a paused state prevents both replies and notices."""

        if self.control.is_paused():
            return RuntimeCycleResult(paused=True, replies=(), notifications=())

        replies = self.worker.poll_once()
        notifications = run_due_notifications(
            self.settings.notifications,
            self.store,
            self._send_notification,
            dry_run=self.settings.runtime.dry_run,
        )
        for result in notifications:
            if result.status == "failed":
                self.alert.notify(
                    f"定时通知 {result.task_id!r} 未发送：{result.error_code or 'unknown'}"
                )
        now = datetime.now(UTC)
        if self._next_retention_purge_at is None or now >= self._next_retention_purge_at:
            self.store.purge_expired(now=now)
            self._next_retention_purge_at = now + timedelta(hours=1)
        return RuntimeCycleResult(paused=False, replies=replies, notifications=notifications)

    def close(self) -> None:
        """Release the adapter even when the runner exits after an error."""

        self.adapter.close()

    def _send_notification(self, target: str, message: str) -> None:
        if self.control.is_paused():
            raise RuntimeError("runtime paused before scheduled notification")
        sent = self.adapter.send(OutboundMessage(conversation=target, text=message), dry_run=False)
        if not sent:
            raise RuntimeError("chat adapter rejected scheduled notification")


class _UnavailableModelFallback:
    """A sentinel that turns missing model credentials into a safe no-send path."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def reply_for(self, _message: object) -> str:
        raise RuntimeError(self.reason)


def _build_fallback(
    settings: AppSettings, *, credential_store: CredentialStore | None = None
) -> object:
    if not settings.llm.enabled:
        return GenericFallback(settings.reply.default_reply)
    api_key = _resolve_api_key(settings, credential_store)
    base_url = settings.llm.base_url or os.getenv(settings.llm.base_url_env)
    model = settings.llm.model or os.getenv(settings.llm.model_env)
    if not all((api_key, base_url, model)):
        return _UnavailableModelFallback("missing cloud model environment variables")
    client = OpenAICompatibleLLM(
        OpenAICompatibleSettings(base_url=base_url, api_key=api_key, model=model)
    )
    return LLMFallbackResponder(client)


def _resolve_api_key(settings: AppSettings, credential_store: CredentialStore | None) -> str | None:
    if settings.llm.credential_name and credential_store is not None:
        try:
            stored = credential_store.get(settings.llm.credential_name)
        except CredentialStoreError:
            stored = None
        if stored:
            return stored
    return os.getenv(settings.llm.api_key_env)


def require_live_send_opt_in(settings: AppSettings) -> None:
    """Reject accidental real sends without a separate explicit environment opt-in."""

    if settings.runtime.dry_run:
        return
    if os.getenv("WECHAT_AUTOREPLY_ALLOW_LIVE_SEND") != "I_UNDERSTAND_THE_RISK":
        raise ConfigurationError(
            "dry_run=false requires WECHAT_AUTOREPLY_ALLOW_LIVE_SEND=I_UNDERSTAND_THE_RISK"
        )
