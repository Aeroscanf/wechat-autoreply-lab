"""UI-independent operations use cases for desktop and CLI clients."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wechat_autoreply.adapters.windows_wechat import (
    WindowsWeChatAdapter,
    WindowsWeChatSettings,
    probe_windows_backend,
)
from wechat_autoreply.application.llm import OpenAICompatibleSettings
from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.application.runner import LocalRuntimeRunner
from wechat_autoreply.application.runtime import (
    AutoReplyRuntime,
    _build_fallback,
    require_live_send_opt_in,
)
from wechat_autoreply.application.runtime_factory import build_app_settings, build_chat_adapter
from wechat_autoreply.config import load_settings
from wechat_autoreply.domain.models import InboundMessage, Rule
from wechat_autoreply.infrastructure.console_store import SQLiteConsoleStore
from wechat_autoreply.infrastructure.control import RuntimeControl
from wechat_autoreply.infrastructure.credentials import CredentialStore


class OperationsService:
    """Coordinate configuration, credentials, simulation, and the single runner."""

    def __init__(
        self,
        *,
        database_path: str | Path = "data/wechat_autoreply.db",
        control_path: str | Path = "data/runtime-control.json",
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.store = SQLiteConsoleStore(database_path)
        self.control = RuntimeControl(control_path)
        self.credentials = credential_store or CredentialStore()
        self.runner = LocalRuntimeRunner(self._create_runtime, self.control)

    def status(self) -> dict[str, object]:
        configuration = self.store.load_configuration()
        return {
            "runner": self.runner.status().as_dict(),
            "runtime": asdict(configuration.runtime),
            "whitelist_count": len(configuration.whitelist),
            "rule_count": len(configuration.rules),
            "notification_count": len(configuration.notifications),
        }

    def health(self) -> dict[str, object]:
        configuration = self.store.load_configuration()
        model = configuration.model
        credential_available = False
        if model.enabled and model.credential_name:
            credential_available = self.credentials.is_available(model.credential_name)
        elif model.enabled:
            credential_available = bool(os.getenv(model.api_key_env))
        adapter_capabilities = self.adapter_capabilities(configuration.runtime.adapter_kind)
        return {
            "database": self.store.database_healthy(),
            "adapter": {
                "kind": configuration.runtime.adapter_kind,
                "backend_installed": adapter_capabilities["available"],
                "detail": adapter_capabilities,
                "dry_run": configuration.runtime.dry_run,
            },
            "model": {
                "enabled": model.enabled,
                "configured": not model.enabled
                or bool(model.base_url or os.getenv(model.base_url_env))
                and bool(model.model or os.getenv(model.model_env)),
                "credential_available": credential_available,
            },
            "whitelist_configured": bool(configuration.whitelist),
        }

    def adapter_capabilities(self, adapter_kind: str | None = None) -> dict[str, object]:
        """Return an import-only capability report that never attaches to WeChat."""

        selected = adapter_kind or self.store.load_configuration().runtime.adapter_kind
        if selected == "fake":
            return {
                "backend_name": "in-memory",
                "backend_version": None,
                "available": True,
                "supports_polling": True,
                "supports_callback_listener": False,
                "supports_exact_chat": True,
                "supports_stable_message_id": True,
                "supports_online_probe": False,
                "active_mode": "polling",
                "wechat_version": None,
                "fallback_reason": None,
            }
        if selected != "windows_wechat_ui":
            return {
                "backend_name": selected,
                "available": False,
                "active_mode": "unavailable",
                "fallback_reason": "unknown_adapter_kind",
            }
        return probe_windows_backend().as_dict()

    def compatibility_check(self, conversation: str | None = None) -> dict[str, object]:
        """Run an explicit zero-send Windows 4.1 probe while runtime stays paused."""

        self.runner.stop()
        self.control.set_paused(True)
        configuration = self.store.load_configuration()
        if conversation is not None and conversation not in configuration.whitelist:
            raise ValueError("compatibility conversation must be in the exact whitelist")
        adapter = WindowsWeChatAdapter(
            WindowsWeChatSettings(
                window_title=configuration.runtime.window_title,
                whitelist=configuration.whitelist,
                enable_live_send=False,
            )
        )
        try:
            return adapter.compatibility_report(conversation)
        finally:
            adapter.close()

    def start(self) -> bool:
        configuration = self.store.load_configuration()
        if not configuration.whitelist:
            raise ValueError("add at least one exact allowlisted conversation before starting")
        adapter_ready, adapter_detail = self._check_adapter_import(
            configuration.runtime.adapter_kind
        )
        if not adapter_ready:
            raise ValueError(
                "Windows adapter imports are unavailable; use the fake adapter or install "
                f"the Windows extra ({adapter_detail})"
            )
        self._validate_model(configuration)
        return self.runner.start()

    def stop(self) -> bool:
        return self.runner.stop()

    def pause(self) -> None:
        self.runner.pause()

    def resume(self) -> None:
        self.runner.resume()

    def save_runtime(self, **values: object) -> dict[str, object]:
        self.runner.reconfigure()
        profile = self.store.save_runtime_profile(
            dry_run=_as_bool(values, "dry_run"),
            timezone=_as_text(values, "timezone"),
            poll_interval_seconds=_as_float(values, "poll_interval_seconds"),
            adapter_kind=_as_text(values, "adapter_kind"),
            window_title=_as_text(values, "window_title"),
            cooldown_seconds=_as_int(values, "cooldown_seconds"),
            default_reply=_as_text(values, "default_reply"),
            max_reply_characters=_as_int(values, "max_reply_characters"),
        )
        return asdict(profile)

    def replace_whitelist(self, conversations: Iterable[str]) -> tuple[str, ...]:
        self.runner.reconfigure()
        return self.store.replace_whitelist(conversations)

    def save_rule(self, values: dict[str, object]) -> Rule:
        self.runner.reconfigure()
        conversation_ids = values.get("conversation_ids")
        if conversation_ids is not None and not isinstance(conversation_ids, list):
            raise ValueError("conversation_ids must be a list of exact conversation names")
        keywords = values.get("keywords")
        if not isinstance(keywords, list):
            raise ValueError("keywords must be a list")
        rule = Rule(
            name=_as_text(values, "name"),
            priority=_as_int(values, "priority"),
            conversation_ids=conversation_ids or None,
            keywords=keywords,
            reply_text=_as_text(values, "reply_text"),
        )
        return self.store.save_rule(rule)

    def delete_rule(self, name: str) -> bool:
        self.runner.reconfigure()
        return self.store.delete_rule(name)

    def reorder_rules(self, names: list[str]) -> None:
        self.runner.reconfigure()
        self.store.reorder_rules(names)

    def save_model(self, values: dict[str, object]) -> dict[str, object]:
        self.runner.reconfigure()
        enabled = _as_bool(values, "enabled")
        provider = _as_text(values, "provider")
        base_url = _as_optional_text(values.get("base_url"))
        model = _as_optional_text(values.get("model"))
        credential_name = _as_optional_text(values.get("credential_name")) or "default"
        secret = _as_optional_text(values.get("api_key"))
        if enabled and (not base_url or not model):
            raise ValueError("an enabled model requires endpoint and model")
        if base_url and model:
            OpenAICompatibleSettings(base_url=base_url, api_key="validation-only", model=model)
        if secret:
            self.credentials.set(credential_name, secret)
        profile = self.store.save_model_profile(
            enabled=enabled,
            provider=provider,
            base_url=base_url,
            model=model,
            credential_name=credential_name,
        )
        return _model_to_dict(
            profile,
            credential_available=self.credentials.is_available(credential_name),
        )

    def simulate(self, *, conversation: str, text: str) -> dict[str, object]:
        configuration = self.store.load_configuration()
        settings = build_app_settings(configuration, database_path=self.store.database_path)
        engine = ReplyEngine(
            whitelist=settings.reply.whitelist,
            rules=settings.reply.rules,
            cooldown=timedelta(0),
            fallback=_build_fallback(settings, credential_store=self.credentials),
        )
        inbound = InboundMessage(
            conversation=_as_text({"conversation": conversation}, "conversation"),
            text=_as_text({"text": text}, "text"),
            received_at=datetime.now(UTC),
        )
        decision = engine.decide(inbound, now=inbound.received_at)
        return {
            "action": decision.action.value,
            "reason": decision.reason,
            "matched_rule": decision.matched_rule,
            "reply_text": decision.outbound_message.text if decision.outbound_message else None,
            "sent": False,
            "mode": "simulation",
        }

    def audit(self, *, limit: int = 100) -> list[dict[str, object]]:
        return [
            {
                "id": record.id,
                "event_at": record.event_at.isoformat(),
                "event_type": record.event_type,
                "outcome": record.outcome,
                "reason": record.reason,
                "conversation_preview": record.conversation_preview,
                "message_preview": record.message_preview,
            }
            for record in self.store.state_store.list_audit(limit=limit)
        ]

    def configuration(self) -> dict[str, object]:
        configuration = self.store.load_configuration()
        return {
            "runtime": asdict(configuration.runtime),
            "whitelist": list(configuration.whitelist),
            "rules": [
                {
                    "name": rule.name,
                    "priority": rule.priority,
                    "conversation_ids": sorted(rule.conversation_ids or ()),
                    "keywords": list(rule.keywords),
                    "reply_text": rule.reply_text,
                }
                for rule in configuration.rules
            ],
            "model": _model_to_dict(
                configuration.model,
                credential_available=self._credential_available(
                    configuration.model.credential_name
                ),
            ),
            "notifications": [asdict(item) for item in self.store.list_notification_summaries()],
            "notification_runs": [
                {
                    "task_id": item.task_id,
                    "scheduled_for": item.scheduled_for.isoformat(),
                    "status": item.status,
                    "finished_at": item.finished_at.isoformat() if item.finished_at else None,
                    "error_code": item.error_code,
                }
                for item in self.store.state_store.list_notification_runs()
            ],
        }

    def import_legacy(
        self,
        *,
        settings_path: str | Path,
        rules_path: str | Path,
        notifications_path: str | Path,
    ) -> None:
        self.runner.reconfigure()
        self.store.import_legacy_configuration(
            load_settings(settings_path, rules_path, notifications_path)
        )

    def _create_runtime(self) -> AutoReplyRuntime:
        configuration = self.store.load_configuration()
        settings = build_app_settings(configuration, database_path=self.store.database_path)
        require_live_send_opt_in(settings)
        return AutoReplyRuntime(
            settings=settings,
            adapter=build_chat_adapter(settings),
            control=self.control,
            credential_store=self.credentials,
        )

    def _validate_model(self, configuration) -> None:
        model = configuration.model
        if not model.enabled:
            return
        if not (model.base_url or os.getenv(model.base_url_env)) or not (
            model.model or os.getenv(model.model_env)
        ):
            raise ValueError("cloud model endpoint and model are incomplete")
        if model.credential_name and self.credentials.is_available(model.credential_name):
            return
        if not os.getenv(model.api_key_env):
            raise ValueError("cloud model credential is unavailable")

    def _credential_available(self, reference: str | None) -> bool:
        return bool(reference and self.credentials.is_available(reference))

    @staticmethod
    def _check_adapter_import(adapter_kind: str) -> tuple[bool, str]:
        """Verify importability without attaching to, or controlling, WeChat."""

        if adapter_kind == "fake":
            return True, "fake adapter selected"
        if adapter_kind != "windows_wechat_ui":
            return False, "unknown adapter kind"
        capabilities = probe_windows_backend()
        detail = capabilities.fallback_reason or capabilities.active_mode
        return capabilities.available, detail


def _model_to_dict(profile, *, credential_available: bool) -> dict[str, object]:
    return {
        "enabled": profile.enabled,
        "provider": profile.provider,
        "base_url": profile.base_url,
        "model": profile.model,
        "credential_name": profile.credential_name,
        "credential_available": credential_available,
    }


def _as_text(values: dict[str, object], key: str) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-blank string")
    return value.strip()


def _as_optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("optional text values must be strings")
    return value.strip() or None


def _as_bool(values: dict[str, object], key: str) -> bool:
    value = values.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _as_float(values: dict[str, object], key: str) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _as_int(values: dict[str, object], key: str) -> int:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


ConsoleService = OperationsService

__all__ = ["ConsoleService", "OperationsService"]
