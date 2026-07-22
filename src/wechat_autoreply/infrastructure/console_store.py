"""Versioned SQLite configuration for the local operations console.

This module keeps operational settings alongside the existing idempotency and
audit tables.  Secrets are deliberately represented by a credential reference
only; the credential value belongs in the operating system credential store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from wechat_autoreply.domain.models import Rule
from wechat_autoreply.infrastructure.scheduler import (
    ScheduledNotification,
    parse_scheduled_notifications,
)
from wechat_autoreply.infrastructure.storage import SQLiteStateStore

_PROVIDERS = frozenset({"custom", "openai", "deepseek", "qwen"})
_DEFAULT_VALUES = {
    "runtime.dry_run": True,
    "runtime.timezone": "Asia/Shanghai",
    "runtime.poll_interval_seconds": 3.0,
    "adapter.kind": "windows_wechat_ui",
    "adapter.window_title": "微信",
    "reply.cooldown_seconds": 60,
    "reply.default_reply": "收到，我会尽快回复你。",
    "reply.max_reply_characters": 400,
    "storage.audit_retention_days": 7,
}


@dataclass(frozen=True, slots=True)
class RuntimeProfile:
    dry_run: bool
    timezone: str
    poll_interval_seconds: float
    adapter_kind: str
    window_title: str
    cooldown_seconds: int
    default_reply: str
    max_reply_characters: int
    audit_retention_days: int


@dataclass(frozen=True, slots=True)
class ModelProfile:
    enabled: bool
    provider: str
    base_url: str | None
    model: str | None
    credential_name: str | None
    api_key_env: str
    base_url_env: str
    model_env: str


@dataclass(frozen=True, slots=True)
class ConsoleConfiguration:
    runtime: RuntimeProfile
    whitelist: tuple[str, ...]
    rules: tuple[Rule, ...]
    model: ModelProfile
    notifications: tuple[ScheduledNotification, ...]


@dataclass(frozen=True, slots=True)
class NotificationSummary:
    id: str
    target: str
    cron: str
    timezone: str
    enabled: bool


class SQLiteConsoleStore:
    """Transactional configuration store shared by CLI, console, and runner."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_store = SQLiteStateStore(self.database_path)
        self.initialize()

    def initialize(self) -> None:
        """Apply idempotent schema migrations and write safe first-run defaults."""

        with self._transaction() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS allowlisted_conversations (
                    conversation TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reply_rules (
                    name TEXT PRIMARY KEY,
                    priority INTEGER NOT NULL,
                    conversation_ids_json TEXT,
                    keywords_json TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    sort_order INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS model_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
                    provider TEXT NOT NULL,
                    base_url TEXT,
                    model TEXT,
                    credential_name TEXT,
                    api_key_env TEXT NOT NULL,
                    base_url_env TEXT NOT NULL,
                    model_env TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS configured_notifications (
                    id TEXT PRIMARY KEY,
                    target TEXT NOT NULL,
                    message TEXT NOT NULL,
                    cron TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
                )
                """
            )
            now = _utc_now_iso()
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)",
                (now,),
            )
            for key, value in _DEFAULT_VALUES.items():
                connection.execute(
                    "INSERT OR IGNORE INTO app_settings(key, value_json) VALUES (?, ?)",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
            connection.execute(
                """
                INSERT OR IGNORE INTO model_profile(
                    id, enabled, provider, base_url, model, credential_name,
                    api_key_env, base_url_env, model_env
                ) VALUES (1, 0, 'custom', NULL, NULL, 'default',
                          'WECHAT_AUTOREPLY_LLM_API_KEY',
                          'WECHAT_AUTOREPLY_LLM_BASE_URL',
                          'WECHAT_AUTOREPLY_LLM_MODEL')
                """
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (2, ?)",
                (now,),
            )

    def load_configuration(self) -> ConsoleConfiguration:
        """Return a validated immutable snapshot for a new runtime instance."""

        values = self._settings_map()
        runtime = RuntimeProfile(
            dry_run=_require_bool(values, "runtime.dry_run"),
            timezone=_require_timezone(values, "runtime.timezone"),
            poll_interval_seconds=_require_positive_number(values, "runtime.poll_interval_seconds"),
            adapter_kind=_require_adapter_kind(values, "adapter.kind"),
            window_title=_require_text(values, "adapter.window_title"),
            cooldown_seconds=_require_nonnegative_int(values, "reply.cooldown_seconds"),
            default_reply=_require_text(values, "reply.default_reply"),
            max_reply_characters=_require_positive_int(values, "reply.max_reply_characters"),
            audit_retention_days=_require_nonnegative_int(values, "storage.audit_retention_days"),
        )
        if len(runtime.default_reply) > runtime.max_reply_characters:
            raise ValueError("default reply exceeds the configured maximum length")
        whitelist = self.list_whitelist()
        rules = self.list_rules()
        for rule in rules:
            if len(rule.reply_text) > runtime.max_reply_characters:
                raise ValueError(f"rule {rule.name!r} exceeds the configured maximum length")
        return ConsoleConfiguration(
            runtime=runtime,
            whitelist=whitelist,
            rules=rules,
            model=self.get_model_profile(),
            notifications=self._load_notifications(whitelist, runtime.timezone),
        )

    def save_runtime_profile(
        self,
        *,
        dry_run: bool,
        timezone: str,
        poll_interval_seconds: float,
        adapter_kind: str,
        window_title: str,
        cooldown_seconds: int,
        default_reply: str,
        max_reply_characters: int,
    ) -> RuntimeProfile:
        """Validate and atomically persist the operational runtime settings."""

        proposed = {
            "runtime.dry_run": dry_run,
            "runtime.timezone": timezone,
            "runtime.poll_interval_seconds": poll_interval_seconds,
            "adapter.kind": adapter_kind,
            "adapter.window_title": window_title,
            "reply.cooldown_seconds": cooldown_seconds,
            "reply.default_reply": default_reply,
            "reply.max_reply_characters": max_reply_characters,
        }
        merged = self._settings_map() | proposed
        profile = RuntimeProfile(
            dry_run=_require_bool(merged, "runtime.dry_run"),
            timezone=_require_timezone(merged, "runtime.timezone"),
            poll_interval_seconds=_require_positive_number(merged, "runtime.poll_interval_seconds"),
            adapter_kind=_require_adapter_kind(merged, "adapter.kind"),
            window_title=_require_text(merged, "adapter.window_title"),
            cooldown_seconds=_require_nonnegative_int(merged, "reply.cooldown_seconds"),
            default_reply=_require_text(merged, "reply.default_reply"),
            max_reply_characters=_require_positive_int(merged, "reply.max_reply_characters"),
            audit_retention_days=_require_nonnegative_int(merged, "storage.audit_retention_days"),
        )
        if len(profile.default_reply) > profile.max_reply_characters:
            raise ValueError("default reply exceeds the configured maximum length")
        self._save_settings(proposed)
        return profile

    def list_whitelist(self) -> tuple[str, ...]:
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT conversation FROM allowlisted_conversations ORDER BY rowid"
            ).fetchall()
        return tuple(str(row["conversation"]) for row in rows)

    def replace_whitelist(self, conversations: Iterable[str]) -> tuple[str, ...]:
        values = _normalise_texts(conversations, "conversation")
        with self._read_connection() as connection:
            notification_targets = {
                str(row["target"])
                for row in connection.execute("SELECT target FROM configured_notifications")
            }
        missing_targets = notification_targets - set(values)
        if missing_targets:
            raise ValueError(
                "cannot remove a notification target from the whitelist: "
                + ", ".join(sorted(missing_targets))
            )
        with self._transaction() as connection:
            connection.execute("DELETE FROM allowlisted_conversations")
            connection.executemany(
                "INSERT INTO allowlisted_conversations(conversation, created_at) VALUES (?, ?)",
                ((value, _utc_now_iso()) for value in values),
            )
        return tuple(values)

    def list_rules(self) -> tuple[Rule, ...]:
        with self._read_connection() as connection:
            rows = connection.execute(
                """
                SELECT name, priority, conversation_ids_json, keywords_json, reply_text
                FROM reply_rules
                ORDER BY priority DESC, sort_order ASC, name ASC
                """
            ).fetchall()
        rules = []
        for row in rows:
            conversation_ids = json.loads(row["conversation_ids_json"] or "[]")
            rules.append(
                Rule(
                    name=str(row["name"]),
                    priority=int(row["priority"]),
                    conversation_ids=conversation_ids or None,
                    keywords=json.loads(row["keywords_json"]),
                    reply_text=str(row["reply_text"]),
                )
            )
        return tuple(rules)

    def save_rule(self, rule: Rule) -> Rule:
        if not isinstance(rule, Rule):
            raise TypeError("rule must be a Rule")
        if len(rule.reply_text) > self.load_configuration().runtime.max_reply_characters:
            raise ValueError("rule reply exceeds the configured maximum length")
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT sort_order FROM reply_rules WHERE name = ?", (rule.name,)
            ).fetchone()
            sort_order = int(row["sort_order"]) if row else _next_rule_order(connection)
            connection.execute(
                """
                INSERT INTO reply_rules(
                    name, priority, conversation_ids_json, keywords_json, reply_text, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    priority = excluded.priority,
                    conversation_ids_json = excluded.conversation_ids_json,
                    keywords_json = excluded.keywords_json,
                    reply_text = excluded.reply_text
                """,
                (
                    rule.name,
                    rule.priority,
                    json.dumps(sorted(rule.conversation_ids or ()), ensure_ascii=False),
                    json.dumps(list(rule.keywords), ensure_ascii=False),
                    rule.reply_text,
                    sort_order,
                ),
            )
        return rule

    def delete_rule(self, name: str) -> bool:
        _require_nonblank(name, "rule name")
        with self._transaction() as connection:
            cursor = connection.execute("DELETE FROM reply_rules WHERE name = ?", (name.strip(),))
            return cursor.rowcount == 1

    def reorder_rules(self, names: Sequence[str]) -> None:
        current = {rule.name for rule in self.list_rules()}
        ordered = _normalise_texts(names, "rule name")
        if set(ordered) != current or len(ordered) != len(current):
            raise ValueError("rule order must include every rule exactly once")
        with self._transaction() as connection:
            connection.executemany(
                "UPDATE reply_rules SET sort_order = ? WHERE name = ?",
                ((index, name) for index, name in enumerate(ordered)),
            )

    def get_model_profile(self) -> ModelProfile:
        with self._read_connection() as connection:
            row = connection.execute("SELECT * FROM model_profile WHERE id = 1").fetchone()
        assert row is not None
        provider = str(row["provider"])
        if provider not in _PROVIDERS:
            raise ValueError(f"unsupported stored model provider: {provider!r}")
        return ModelProfile(
            enabled=bool(row["enabled"]),
            provider=provider,
            base_url=_optional_text(row["base_url"]),
            model=_optional_text(row["model"]),
            credential_name=_optional_text(row["credential_name"]),
            api_key_env=str(row["api_key_env"]),
            base_url_env=str(row["base_url_env"]),
            model_env=str(row["model_env"]),
        )

    def save_model_profile(
        self,
        *,
        enabled: bool,
        provider: str,
        base_url: str | None,
        model: str | None,
        credential_name: str | None = "default",
    ) -> ModelProfile:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        provider = _require_nonblank(provider, "provider")
        if provider not in _PROVIDERS:
            raise ValueError(f"unsupported model provider: {provider!r}")
        base_url = _optional_text(base_url)
        model = _optional_text(model)
        credential_name = _optional_text(credential_name)
        if enabled and (not base_url or not model or not credential_name):
            raise ValueError("an enabled model requires endpoint, model, and credential reference")
        current = self.get_model_profile()
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE model_profile
                SET enabled = ?, provider = ?, base_url = ?, model = ?, credential_name = ?
                WHERE id = 1
                """,
                (int(enabled), provider, base_url, model, credential_name),
            )
        return ModelProfile(
            enabled=enabled,
            provider=provider,
            base_url=base_url,
            model=model,
            credential_name=credential_name,
            api_key_env=current.api_key_env,
            base_url_env=current.base_url_env,
            model_env=current.model_env,
        )

    def list_notification_summaries(self) -> tuple[NotificationSummary, ...]:
        with self._read_connection() as connection:
            rows = connection.execute(
                """
                SELECT id, target, cron, timezone, enabled
                FROM configured_notifications ORDER BY id
                """
            ).fetchall()
        return tuple(
            NotificationSummary(
                id=str(row["id"]),
                target=str(row["target"]),
                cron=str(row["cron"]),
                timezone=str(row["timezone"]),
                enabled=bool(row["enabled"]),
            )
            for row in rows
        )

    def import_legacy_configuration(self, settings: object) -> None:
        """Import the validated result of the first-version JSON loader."""

        runtime = settings.runtime
        adapter = settings.adapter
        reply = settings.reply
        llm = settings.llm
        notifications = settings.notifications
        self.save_runtime_profile(
            dry_run=runtime.dry_run,
            timezone=runtime.timezone.key,
            poll_interval_seconds=runtime.poll_interval_seconds,
            adapter_kind=adapter.kind,
            window_title=adapter.window_title,
            cooldown_seconds=reply.cooldown_seconds,
            default_reply=reply.default_reply,
            max_reply_characters=reply.max_reply_characters,
        )
        self.replace_whitelist(reply.whitelist)
        with self._transaction() as connection:
            connection.execute("DELETE FROM reply_rules")
        for rule in reply.rules:
            self.save_rule(rule)
        self._replace_notifications(notifications)
        self._import_legacy_model(llm)

    def database_healthy(self) -> bool:
        try:
            with self._read_connection() as connection:
                connection.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def _import_legacy_model(self, llm: object) -> None:
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE model_profile
                SET enabled = ?, api_key_env = ?, base_url_env = ?, model_env = ?
                WHERE id = 1
                """,
                (
                    int(bool(llm.enabled)),
                    str(llm.api_key_env),
                    str(llm.base_url_env),
                    str(llm.model_env),
                ),
            )

    def _replace_notifications(self, notifications: Iterable[ScheduledNotification]) -> None:
        with self._transaction() as connection:
            connection.execute("DELETE FROM configured_notifications")
            connection.executemany(
                """
                INSERT INTO configured_notifications(id, target, message, cron, timezone, enabled)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        notification.id,
                        notification.target,
                        notification.message,
                        notification.cron.source,
                        notification.timezone.key,
                        int(notification.enabled),
                    )
                    for notification in notifications
                ),
            )

    def _load_notifications(
        self, whitelist: tuple[str, ...], default_timezone: str
    ) -> tuple[ScheduledNotification, ...]:
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT id, target, message, cron, timezone, enabled FROM configured_notifications"
            ).fetchall()
        raw = [
            {
                "id": row["id"],
                "target": row["target"],
                "message": row["message"],
                "cron": row["cron"],
                "timezone": row["timezone"],
                "enabled": bool(row["enabled"]),
            }
            for row in rows
        ]
        return tuple(
            parse_scheduled_notifications(
                raw, allowed_targets=whitelist, default_timezone=default_timezone
            )
        )

    def _settings_map(self) -> dict[str, object]:
        with self._read_connection() as connection:
            rows = connection.execute("SELECT key, value_json FROM app_settings").fetchall()
        return {str(row["key"]): json.loads(str(row["value_json"])) for row in rows}

    def _save_settings(self, values: dict[str, object]) -> None:
        with self._transaction() as connection:
            connection.executemany(
                """
                INSERT INTO app_settings(key, value_json) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                ((key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()),
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()


def _next_rule_order(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT COALESCE(MAX(sort_order), -1) AS maximum FROM reply_rules"
    ).fetchone()
    return int(row["maximum"]) + 1


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _normalise_texts(values: Iterable[str], label: str) -> list[str]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label}s must be an iterable of strings")
    result = []
    seen = set()
    for value in values:
        normalized = _require_nonblank(value, label)
        if normalized in seen:
            raise ValueError(f"duplicate {label}: {normalized!r}")
        seen.add(normalized)
        result.append(normalized)
    return result


def _require_nonblank(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-blank string")
    return value.strip()


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return _require_nonblank(value, "value")


def _require_text(values: dict[str, object], key: str) -> str:
    return _require_nonblank(values.get(key), key)


def _require_bool(values: dict[str, object], key: str) -> bool:
    value = values.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _require_positive_number(values: dict[str, object], key: str) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{key} must be a positive number")
    return float(value)


def _require_nonnegative_int(values: dict[str, object], key: str) -> int:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer")
    return value


def _require_positive_int(values: dict[str, object], key: str) -> int:
    value = _require_nonnegative_int(values, key)
    if value == 0:
        raise ValueError(f"{key} must be a positive integer")
    return value


def _require_timezone(values: dict[str, object], key: str) -> str:
    value = _require_text(values, key)
    ZoneInfo(value)
    return value


def _require_adapter_kind(values: dict[str, object], key: str) -> str:
    value = _require_text(values, key)
    if value not in {"fake", "windows_wechat_ui"}:
        raise ValueError(f"{key} must be 'fake' or 'windows_wechat_ui'")
    return value


__all__ = [
    "ConsoleConfiguration",
    "ModelProfile",
    "NotificationSummary",
    "RuntimeProfile",
    "SQLiteConsoleStore",
]
