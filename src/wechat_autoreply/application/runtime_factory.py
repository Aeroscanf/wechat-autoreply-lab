"""Build one runtime from persisted console configuration."""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.adapters.windows_wechat import (
    WindowsWeChatAdapter,
    WindowsWeChatSettings,
)
from wechat_autoreply.config import (
    AdapterSettings,
    AppSettings,
    LLMSettings,
    ReplySettings,
    RuntimeSettings,
    StorageSettings,
)
from wechat_autoreply.infrastructure.console_store import ConsoleConfiguration


def build_app_settings(
    configuration: ConsoleConfiguration, *, database_path: str | Path
) -> AppSettings:
    """Translate the storage snapshot to the established runtime settings contract."""

    profile = configuration.runtime
    model = configuration.model
    return AppSettings(
        runtime=RuntimeSettings(
            dry_run=profile.dry_run,
            timezone=ZoneInfo(profile.timezone),
            poll_interval_seconds=profile.poll_interval_seconds,
        ),
        adapter=AdapterSettings(kind=profile.adapter_kind, window_title=profile.window_title),
        reply=ReplySettings(
            whitelist=configuration.whitelist,
            cooldown_seconds=profile.cooldown_seconds,
            default_reply=profile.default_reply,
            max_reply_characters=profile.max_reply_characters,
            rules=configuration.rules,
        ),
        llm=LLMSettings(
            enabled=model.enabled,
            api_key_env=model.api_key_env,
            base_url_env=model.base_url_env,
            model_env=model.model_env,
            provider=model.provider,
            base_url=model.base_url,
            model=model.model,
            credential_name=model.credential_name,
        ),
        storage=StorageSettings(
            database_path=Path(database_path),
            audit_retention_days=profile.audit_retention_days,
        ),
        notifications=configuration.notifications,
    )


def build_chat_adapter(settings: AppSettings):
    """Create the requested adapter without connecting to WeChat prematurely."""

    if settings.adapter.kind == "fake":
        return InMemoryChatAdapter()
    if settings.adapter.kind == "windows_wechat_ui":
        return WindowsWeChatAdapter(
            WindowsWeChatSettings(
                window_title=settings.adapter.window_title,
                whitelist=settings.reply.whitelist,
                enable_live_send=not settings.runtime.dry_run,
            )
        )
    raise ValueError(f"unsupported adapter kind: {settings.adapter.kind}")


__all__ = ["build_app_settings", "build_chat_adapter"]
