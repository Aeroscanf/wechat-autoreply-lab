"""SQLite-backed runtime state with privacy-preserving audit fields.

The store deliberately accepts hashes rather than raw conversation and message
content.  ``make_dedupe_key`` can be used at the application boundary to build
the required ``conversation + timestamp + content`` idempotency key without
persisting any of those plaintext values.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

_FINAL_NOTIFICATION_STATUSES = frozenset({"sent", "dry_run", "failed"})


def stable_hash(value: str) -> str:
    """Return a stable SHA-256 hexadecimal hash for a transient plaintext value."""

    if not isinstance(value, str):
        raise TypeError("value must be a string")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def make_dedupe_key(
    conversation: str,
    occurred_at: datetime,
    content: str,
    *,
    sender: str | None = None,
    message_id: str | None = None,
    source: str = "adapter",
) -> str:
    """Build a content-sensitive dedupe key without storing plaintext input.

    Stable adapter message IDs take precedence.  Otherwise the key includes the
    sender and UTC observation time, allowing legitimate repeated text while
    still making a repeated delivery of the same observation idempotent.
    """

    _require_text("conversation", conversation)
    _require_text("content", content, allow_empty=True)
    _require_text("source", source)
    if message_id:
        _require_text("message_id", message_id)
        return stable_hash("\x1f".join(("id", source, conversation, message_id)))
    return stable_hash(
        "\x1f".join(
            (
                "fallback",
                source,
                conversation,
                sender or "",
                _as_utc_iso(occurred_at),
                content,
            )
        )
    )


@dataclass(frozen=True, slots=True)
class AuditRecord:
    id: int
    event_at: datetime
    event_type: str
    outcome: str
    conversation_hash: str | None
    message_hash: str | None
    reason: str | None
    conversation_preview: str | None = None
    message_preview: str | None = None


@dataclass(frozen=True, slots=True)
class NotificationRun:
    task_id: str
    scheduled_for: datetime
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class RetentionResult:
    audit_records_deleted: int
    dedupe_records_deleted: int
    notification_runs_deleted: int


class SQLiteStateStore:
    """Small, process-safe SQLite state store for a single local worker.

    Each mutating operation has its own short ``BEGIN IMMEDIATE`` transaction.
    This makes duplicate message claims and scheduled-send claims atomic across
    concurrent threads or accidentally started worker processes.
    """

    def __init__(self, database_path: str | Path, *, retention_days: int = 7) -> None:
        if isinstance(retention_days, bool) or retention_days < 0:
            raise ValueError("retention_days must be a non-negative integer")
        if not isinstance(retention_days, int):
            raise TypeError("retention_days must be an integer")

        self.database_path = Path(database_path)
        self.retention_days = retention_days
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def initialize(self) -> None:
        """Create the schema if it does not yet exist."""

        with self._read_connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_messages (
                    dedupe_key TEXT PRIMARY KEY,
                    conversation_hash TEXT,
                    message_hash TEXT,
                    received_at TEXT NOT NULL,
                    claimed_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    conversation_hash TEXT,
                    message_hash TEXT,
                    reason TEXT
                )
                """
            )
            _add_column_if_missing(connection, "audit_log", "conversation_preview", "TEXT")
            _add_column_if_missing(connection, "audit_log", "message_preview", "TEXT")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS notification_runs (
                    task_id TEXT NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('running', 'sent', 'dry_run', 'failed')
                    ),
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    error_code TEXT,
                    PRIMARY KEY (task_id, scheduled_for)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_log_event_at ON audit_log(event_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_processed_messages_claimed_at "
                "ON processed_messages(claimed_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_notification_runs_started_at "
                "ON notification_runs(started_at)"
            )

    def claim_message(
        self,
        dedupe_key: str,
        *,
        conversation_hash: str | None = None,
        message_hash: str | None = None,
        received_at: datetime | None = None,
        claimed_at: datetime | None = None,
    ) -> bool:
        """Atomically claim a message, returning false when it was seen before."""

        _require_text("dedupe_key", dedupe_key)
        _require_optional_text("conversation_hash", conversation_hash)
        _require_optional_text("message_hash", message_hash)
        claimed_at = claimed_at or _utc_now()
        received_at = received_at or claimed_at

        with self._transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO processed_messages (
                    dedupe_key, conversation_hash, message_hash, received_at, claimed_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO NOTHING
                """,
                (
                    dedupe_key,
                    conversation_hash,
                    message_hash,
                    _as_utc_iso(received_at),
                    _as_utc_iso(claimed_at),
                ),
            )
            return cursor.rowcount == 1

    def is_message_claimed(self, dedupe_key: str) -> bool:
        """Return whether a dedupe key is still present in the retention window."""

        _require_text("dedupe_key", dedupe_key)
        with self._read_connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM processed_messages WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
        return row is not None

    def record_audit(
        self,
        event_type: str,
        outcome: str,
        *,
        conversation_hash: str | None = None,
        message_hash: str | None = None,
        reason: str | None = None,
        conversation_preview: str | None = None,
        message_preview: str | None = None,
        event_at: datetime | None = None,
    ) -> AuditRecord:
        """Append metadata-only audit data and return the persisted record."""

        _require_text("event_type", event_type)
        _require_text("outcome", outcome)
        _require_optional_text("conversation_hash", conversation_hash)
        _require_optional_text("message_hash", message_hash)
        _require_optional_text("reason", reason)
        _require_optional_preview("conversation_preview", conversation_preview)
        _require_optional_preview("message_preview", message_preview)
        event_at = event_at or _utc_now()
        event_at_iso = _as_utc_iso(event_at)

        with self._transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO audit_log (
                    event_at, event_type, outcome, conversation_hash, message_hash, reason,
                    conversation_preview, message_preview
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_at_iso,
                    event_type,
                    outcome,
                    conversation_hash,
                    message_hash,
                    reason,
                    conversation_preview,
                    message_preview,
                ),
            )
            record_id = int(cursor.lastrowid)

        return AuditRecord(
            id=record_id,
            event_at=_from_utc_iso(event_at_iso),
            event_type=event_type,
            outcome=outcome,
            conversation_hash=conversation_hash,
            message_hash=message_hash,
            reason=reason,
            conversation_preview=conversation_preview,
            message_preview=message_preview,
        )

    def list_audit(self, *, limit: int = 100) -> list[AuditRecord]:
        """List the newest metadata-only audit records first."""

        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._read_connection() as connection:
            rows = connection.execute(
                """
                SELECT id, event_at, event_type, outcome,
                       conversation_hash, message_hash, reason,
                       conversation_preview, message_preview
                FROM audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [_audit_record_from_row(row) for row in rows]

    def claim_notification_run(
        self,
        task_id: str,
        scheduled_for: datetime,
        *,
        started_at: datetime | None = None,
    ) -> bool:
        """Atomically reserve one scheduled notification execution.

        A reservation is never automatically released.  If the process dies
        after sending but before completion, a later process will *not* send
        the same notification again, prioritising at-most-once delivery.
        """

        _require_text("task_id", task_id)
        started_at = started_at or _utc_now()
        scheduled_for_iso = _as_utc_iso(scheduled_for)
        started_at_iso = _as_utc_iso(started_at)

        with self._transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO notification_runs (
                    task_id, scheduled_for, status, started_at
                ) VALUES (?, ?, 'running', ?)
                ON CONFLICT(task_id, scheduled_for) DO NOTHING
                """,
                (task_id, scheduled_for_iso, started_at_iso),
            )
            return cursor.rowcount == 1

    def complete_notification_run(
        self,
        task_id: str,
        scheduled_for: datetime,
        status: str,
        *,
        finished_at: datetime | None = None,
        error_code: str | None = None,
    ) -> NotificationRun:
        """Finish a claimed notification run exactly once."""

        _require_text("task_id", task_id)
        if status not in _FINAL_NOTIFICATION_STATUSES:
            raise ValueError(
                f"status must be one of: {', '.join(sorted(_FINAL_NOTIFICATION_STATUSES))}"
            )
        _require_optional_text("error_code", error_code)
        if status != "failed" and error_code is not None:
            raise ValueError("error_code is only valid for failed runs")

        finished_at = finished_at or _utc_now()
        scheduled_for_iso = _as_utc_iso(scheduled_for)
        finished_at_iso = _as_utc_iso(finished_at)
        with self._transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE notification_runs
                SET status = ?, finished_at = ?, error_code = ?
                WHERE task_id = ? AND scheduled_for = ? AND status = 'running'
                """,
                (status, finished_at_iso, error_code, task_id, scheduled_for_iso),
            )
            if cursor.rowcount != 1:
                existing = connection.execute(
                    """
                    SELECT status FROM notification_runs
                    WHERE task_id = ? AND scheduled_for = ?
                    """,
                    (task_id, scheduled_for_iso),
                ).fetchone()
                if existing is None:
                    raise KeyError("notification run has not been claimed")
                raise RuntimeError(
                    f"notification run is already complete with status {existing['status']!r}"
                )
            row = connection.execute(
                """
                SELECT task_id, scheduled_for, status, started_at, finished_at, error_code
                FROM notification_runs
                WHERE task_id = ? AND scheduled_for = ?
                """,
                (task_id, scheduled_for_iso),
            ).fetchone()

        assert row is not None
        return _notification_run_from_row(row)

    def get_notification_run(self, task_id: str, scheduled_for: datetime) -> NotificationRun | None:
        """Return the state for one scheduled execution, if any."""

        _require_text("task_id", task_id)
        scheduled_for_iso = _as_utc_iso(scheduled_for)
        with self._read_connection() as connection:
            row = connection.execute(
                """
                SELECT task_id, scheduled_for, status, started_at, finished_at, error_code
                FROM notification_runs
                WHERE task_id = ? AND scheduled_for = ?
                """,
                (task_id, scheduled_for_iso),
            ).fetchone()
        return _notification_run_from_row(row) if row is not None else None

    def list_notification_runs(self, *, limit: int = 50) -> list[NotificationRun]:
        """List recent scheduled execution results for local console diagnostics."""

        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._read_connection() as connection:
            rows = connection.execute(
                """
                SELECT task_id, scheduled_for, status, started_at, finished_at, error_code
                FROM notification_runs ORDER BY started_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [_notification_run_from_row(row) for row in rows]

    def purge_expired(self, *, now: datetime | None = None) -> RetentionResult:
        """Delete dedupe, audit, and notification state outside retention."""

        now = now or _utc_now()
        cutoff = now - timedelta(days=self.retention_days)
        cutoff_iso = _as_utc_iso(cutoff)
        with self._transaction() as connection:
            audit = connection.execute(
                "DELETE FROM audit_log WHERE event_at < ?", (cutoff_iso,)
            ).rowcount
            dedupe = connection.execute(
                "DELETE FROM processed_messages WHERE claimed_at < ?", (cutoff_iso,)
            ).rowcount
            notifications = connection.execute(
                "DELETE FROM notification_runs WHERE started_at < ?", (cutoff_iso,)
            ).rowcount
        return RetentionResult(
            audit_records_deleted=audit,
            dedupe_records_deleted=dedupe,
            notification_runs_deleted=notifications,
        )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=5,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield and close a non-transactional connection on every platform."""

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


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc_iso(value: datetime) -> str:
    if not isinstance(value, datetime):
        raise TypeError("timestamp must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _from_utc_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("stored timestamp is missing a timezone")
    return parsed.astimezone(UTC)


def _require_text(name: str, value: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ValueError(f"{name} must not be blank")


def _require_optional_text(name: str, value: str | None) -> None:
    if value is not None:
        _require_text(name, value)


def _require_optional_preview(name: str, value: str | None) -> None:
    if value is not None:
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a string")
        if len(value) > 240:
            raise ValueError(f"{name} must be 240 characters or fewer")


def _add_column_if_missing(
    connection: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    columns = {str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _audit_record_from_row(row: sqlite3.Row) -> AuditRecord:
    return AuditRecord(
        id=int(row["id"]),
        event_at=_from_utc_iso(str(row["event_at"])),
        event_type=str(row["event_type"]),
        outcome=str(row["outcome"]),
        conversation_hash=row["conversation_hash"],
        message_hash=row["message_hash"],
        reason=row["reason"],
        conversation_preview=row["conversation_preview"],
        message_preview=row["message_preview"],
    )


def _notification_run_from_row(row: sqlite3.Row) -> NotificationRun:
    finished_at = row["finished_at"]
    return NotificationRun(
        task_id=str(row["task_id"]),
        scheduled_for=_from_utc_iso(str(row["scheduled_for"])),
        status=str(row["status"]),
        started_at=_from_utc_iso(str(row["started_at"])),
        finished_at=_from_utc_iso(str(finished_at)) if finished_at else None,
        error_code=row["error_code"],
    )
