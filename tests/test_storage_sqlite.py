from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from wechat_autoreply.infrastructure.storage import SQLiteStateStore, make_dedupe_key


def test_message_claim_is_idempotent() -> None:
    with TemporaryDirectory() as tmp:
        database_path = Path(tmp) / "state.sqlite3"
        store = SQLiteStateStore(database_path)
        observed_at = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)

        assert store.claim_message(
            "dedupe-key",
            conversation_hash="conversation-hash",
            message_hash="message-hash",
            received_at=observed_at,
            claimed_at=observed_at,
        )
        assert not store.claim_message("dedupe-key", claimed_at=observed_at)
        assert store.is_message_claimed("dedupe-key")


def test_stable_message_ids_allow_identical_text_as_distinct_messages() -> None:
    observed_at = datetime(2025, 1, 1, tzinfo=UTC)

    first = make_dedupe_key(
        "chat",
        observed_at,
        "same",
        sender="Alice",
        message_id="message-1",
    )
    second = make_dedupe_key(
        "chat",
        observed_at,
        "same",
        sender="Alice",
        message_id="message-2",
    )

    assert first != second


def test_notification_run_cannot_be_claimed_or_completed_twice() -> None:
    with TemporaryDirectory() as tmp:
        database_path = Path(tmp) / "state.sqlite3"
        store = SQLiteStateStore(database_path)
        slot = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)

        assert store.claim_notification_run("daily", slot, started_at=slot)
        assert not store.claim_notification_run("daily", slot, started_at=slot)
        completed = store.complete_notification_run("daily", slot, "sent", finished_at=slot)
        assert completed.status == "sent"
        assert store.get_notification_run("daily", slot) == completed
        try:
            store.complete_notification_run("daily", slot, "sent", finished_at=slot)
        except RuntimeError:
            pass
        else:
            raise AssertionError("completing twice should raise RuntimeError")


def test_retention_purges_all_runtime_tables() -> None:
    with TemporaryDirectory() as tmp:
        database_path = Path(tmp) / "state.sqlite3"
        store = SQLiteStateStore(database_path, retention_days=7)
        now = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)
        old = now - timedelta(days=8)
        recent = now - timedelta(days=6)

        store.claim_message("old-message", claimed_at=old)
        store.claim_message("recent-message", claimed_at=recent)
        store.record_audit("old", "ignored", event_at=old)
        store.record_audit("recent", "ignored", event_at=recent)
        store.claim_notification_run("old-task", old, started_at=old)
        store.complete_notification_run("old-task", old, "sent", finished_at=old)
        store.claim_notification_run("recent-task", recent, started_at=recent)
        store.complete_notification_run("recent-task", recent, "sent", finished_at=recent)

        result = store.purge_expired(now=now)

        assert result.audit_records_deleted == 1
        assert result.dedupe_records_deleted == 1
        assert result.notification_runs_deleted == 1
        assert not store.is_message_claimed("old-message")
        assert store.is_message_claimed("recent-message")
        assert [record.event_type for record in store.list_audit()] == ["recent"]
        assert store.get_notification_run("old-task", old) is None
        assert store.get_notification_run("recent-task", recent) is not None
        assert [run.task_id for run in store.list_notification_runs()] == ["recent-task"]


def test_timezone_aware_timestamps_are_required() -> None:
    with TemporaryDirectory() as tmp:
        database_path = Path(tmp) / "state.sqlite3"
        store = SQLiteStateStore(database_path)
        try:
            store.claim_message("key", received_at=datetime(2026, 7, 20, 1, 0))
        except ValueError:
            pass
        else:
            raise AssertionError("naive timestamp should raise ValueError")
