"""Strict, dependency-free loading for the three local JSON configuration files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from wechat_autoreply.domain.models import Rule
from wechat_autoreply.infrastructure.scheduler import (
    ScheduledNotification,
    parse_scheduled_notifications,
)


class ConfigurationError(ValueError):
    """Raised when a local configuration is missing or unsafe to run."""


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    dry_run: bool
    timezone: ZoneInfo
    poll_interval_seconds: float


@dataclass(frozen=True, slots=True)
class AdapterSettings:
    kind: str
    window_title: str


@dataclass(frozen=True, slots=True)
class ReplySettings:
    whitelist: tuple[str, ...]
    cooldown_seconds: int
    default_reply: str
    max_reply_characters: int
    rules: tuple[Rule, ...]


@dataclass(frozen=True, slots=True)
class LLMSettings:
    enabled: bool
    api_key_env: str
    base_url_env: str
    model_env: str
    provider: str = "custom"
    base_url: str | None = None
    model: str | None = None
    credential_name: str | None = None


@dataclass(frozen=True, slots=True)
class StorageSettings:
    database_path: Path
    audit_retention_days: int


@dataclass(frozen=True, slots=True)
class AppSettings:
    runtime: RuntimeSettings
    adapter: AdapterSettings
    reply: ReplySettings
    llm: LLMSettings
    storage: StorageSettings
    notifications: tuple[ScheduledNotification, ...]


def load_settings(
    settings_path: str | Path,
    rules_path: str | Path,
    notifications_path: str | Path,
) -> AppSettings:
    """Load all runtime configuration, rejecting unsafe or malformed values."""

    raw_settings = _load_json_object(settings_path)
    raw_rules = _load_json_object(rules_path)
    raw_notifications = _load_json_object(notifications_path)

    runtime_raw = _required_object(raw_settings, "runtime")
    adapter_raw = _required_object(raw_settings, "adapter")
    reply_raw = _required_object(raw_settings, "reply")
    llm_raw = _required_object(raw_settings, "llm")
    storage_raw = _required_object(raw_settings, "storage")

    runtime = _parse_runtime(runtime_raw)
    adapter = _parse_adapter(adapter_raw)
    reply = _parse_reply(reply_raw, raw_rules)
    llm = _parse_llm(llm_raw)
    storage = _parse_storage(storage_raw)
    try:
        notifications = tuple(
            parse_scheduled_notifications(
                raw_notifications,
                allowed_targets=reply.whitelist,
                default_timezone=runtime.timezone.key,
            )
        )
    except (TypeError, ValueError) as error:
        raise ConfigurationError(f"invalid notifications configuration: {error}") from error
    return AppSettings(
        runtime=runtime,
        adapter=adapter,
        reply=reply,
        llm=llm,
        storage=storage,
        notifications=notifications,
    )


def _load_json_object(path: str | Path) -> Mapping[str, Any]:
    source = Path(path)
    try:
        parsed = json.loads(source.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigurationError(f"cannot read configuration file: {source}") from error
    except json.JSONDecodeError as error:
        raise ConfigurationError(f"invalid JSON in {source}: {error.msg}") from error
    if not isinstance(parsed, Mapping):
        raise ConfigurationError(f"configuration root must be an object: {source}")
    return parsed


def _parse_runtime(raw: Mapping[str, Any]) -> RuntimeSettings:
    dry_run = _required_bool(raw, "dry_run")
    timezone_name = _required_text(raw, "timezone")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ConfigurationError(f"unknown runtime timezone: {timezone_name!r}") from error
    poll_interval = _required_positive_number(raw, "poll_interval_seconds")
    return RuntimeSettings(
        dry_run=dry_run,
        timezone=timezone,
        poll_interval_seconds=poll_interval,
    )


def _parse_adapter(raw: Mapping[str, Any]) -> AdapterSettings:
    kind = _required_text(raw, "kind")
    if kind not in {"windows_wechat_ui", "fake"}:
        raise ConfigurationError("adapter.kind must be 'windows_wechat_ui' or 'fake'")
    return AdapterSettings(kind=kind, window_title=_required_text(raw, "window_title"))


def _parse_reply(raw: Mapping[str, Any], raw_rules: Mapping[str, Any]) -> ReplySettings:
    whitelist = _required_text_tuple(raw, "whitelist")
    if not whitelist:
        raise ConfigurationError("reply.whitelist must contain at least one conversation")
    cooldown_seconds = _required_nonnegative_int(raw, "cooldown_seconds")
    default_reply = _required_text(raw, "default_reply")
    max_characters = _required_positive_int(raw, "max_reply_characters")
    if len(default_reply) > max_characters:
        raise ConfigurationError("reply.default_reply exceeds max_reply_characters")

    rules_section = _required_object(raw_rules, "reply")
    raw_rule_items = rules_section.get("rules", [])
    if not isinstance(raw_rule_items, list):
        raise ConfigurationError("reply.rules must be a list")
    rules: list[Rule] = []
    for index, item in enumerate(raw_rule_items):
        if not isinstance(item, Mapping):
            raise ConfigurationError(f"reply.rules[{index}] must be an object")
        try:
            rule = Rule(**dict(item))
        except (TypeError, ValueError) as error:
            raise ConfigurationError(f"invalid reply.rules[{index}]: {error}") from error
        if len(rule.reply_text) > max_characters:
            raise ConfigurationError(
                f"reply.rules[{index}].reply_text exceeds max_reply_characters"
            )
        rules.append(rule)
    return ReplySettings(
        whitelist=whitelist,
        cooldown_seconds=cooldown_seconds,
        default_reply=default_reply,
        max_reply_characters=max_characters,
        rules=tuple(rules),
    )


def _parse_llm(raw: Mapping[str, Any]) -> LLMSettings:
    return LLMSettings(
        enabled=_required_bool(raw, "enabled"),
        api_key_env=_required_text(raw, "api_key_env"),
        base_url_env=_required_text(raw, "base_url_env"),
        model_env=_required_text(raw, "model_env"),
    )


def _parse_storage(raw: Mapping[str, Any]) -> StorageSettings:
    configured_path = _required_text(raw, "database_path")
    return StorageSettings(
        database_path=Path(configured_path),
        audit_retention_days=_required_nonnegative_int(raw, "audit_retention_days"),
    )


def _required_object(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise ConfigurationError(f"{key} must be an object")
    return value


def _required_text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{key} must be a non-blank string")
    return value.strip()


def _required_text_tuple(raw: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key)
    if not isinstance(value, list):
        raise ConfigurationError(f"{key} must be a list of non-blank strings")
    values = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ConfigurationError(f"{key} must be a list of non-blank strings")
        values.append(entry.strip())
    if len(set(values)) != len(values):
        raise ConfigurationError(f"{key} must not contain duplicate conversations")
    return tuple(values)


def _required_bool(raw: Mapping[str, Any], key: str) -> bool:
    value = raw.get(key)
    if not isinstance(value, bool):
        raise ConfigurationError(f"{key} must be a boolean")
    return value


def _required_positive_number(raw: Mapping[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigurationError(f"{key} must be a positive number")
    return float(value)


def _required_nonnegative_int(raw: Mapping[str, Any], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigurationError(f"{key} must be a non-negative integer")
    return value


def _required_positive_int(raw: Mapping[str, Any], key: str) -> int:
    value = _required_nonnegative_int(raw, key)
    if value == 0:
        raise ConfigurationError(f"{key} must be a positive integer")
    return value
