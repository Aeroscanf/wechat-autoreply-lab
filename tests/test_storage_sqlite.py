from __future__ import annotations

import unittest
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from wechat_autoreply.infrastructure.storage import (
    SQLiteAuditStore,
    SQLiteStateStore,
    stable_hash,
)

UTC = UTC


@dataclass
class _Message:
    conversation: str
    text: str
    received_at: datetime


@dataclass
class _Decision:
    reason: str


class SQLiteStateStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = TemporaryDirectory()
        self.database_path = Path(self.temp_directory.name) / "state.sqlite3"

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def test_message_claim_is_idempotent(self) -> None:
        store = SQLiteStateStore(self.database_path)
        observed_at = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)

        self.assertTrue(
            store.claim_message(
                "dedupe-key",
                conversation_hash="conversation-hash",
                message_hash="message-hash",
                received_at=observed_at,
                claimed_at=observed_at,
            )
        )
        self.assertFalse(store.claim_message("dedupe-key", claimed_at=observed_at))
        self.assertTrue(store.is_message_claimed("dedupe-key"))

    def test_audit_facade_does_not_persist_plaintext_fields(self) -> None:
        store = SQLiteAuditStore(self.database_path)
        message = _Message(
            conversation="测试群聊",
            text="这段正文只应在内存中使用",
            received_at=datetime(2026, 7, 20, 1, 0, tzinfo=UTC),
        )

        self.assertTrue(store.record_processed(message, _Decision("rule_matched"), True))
        self.assertTrue(store.seen_before(message))
        self.assertFalse(store.record_processed(message, _Decision("rule_matched"), True))

        [record] = store.list_audit()
        self.assertEqual(record.outcome, "sent")
        self.assertEqual(record.reason, "rule_matched")
        self.assertEqual(record.conversation_hash, stable_hash(message.conversation))
        self.assertEqual(record.message_hash, stable_hash(message.text))
        self.assertNotEqual(record.conversation_hash, message.conversation)
        self.assertNotEqual(record.message_hash, message.text)

    def test_notification_run_cannot_be_claimed_or_completed_twice(self) -> None:
        store = SQLiteStateStore(self.database_path)
        slot = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)

        self.assertTrue(store.claim_notification_run("daily", slot, started_at=slot))
        self.assertFalse(store.claim_notification_run("daily", slot, started_at=slot))
        completed = store.complete_notification_run("daily", slot, "sent", finished_at=slot)
        self.assertEqual(completed.status, "sent")
        self.assertEqual(store.get_notification_run("daily", slot), completed)
        with self.assertRaises(RuntimeError):
            store.complete_notification_run("daily", slot, "sent", finished_at=slot)

    def test_retention_purges_all_runtime_tables(self) -> None:
        store = SQLiteStateStore(self.database_path, retention_days=7)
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

        self.assertEqual(result.audit_records_deleted, 1)
        self.assertEqual(result.dedupe_records_deleted, 1)
        self.assertEqual(result.notification_runs_deleted, 1)
        self.assertFalse(store.is_message_claimed("old-message"))
        self.assertTrue(store.is_message_claimed("recent-message"))
        self.assertEqual([record.event_type for record in store.list_audit()], ["recent"])
        self.assertIsNone(store.get_notification_run("old-task", old))
        self.assertIsNotNone(store.get_notification_run("recent-task", recent))

    def test_timezone_aware_timestamps_are_required(self) -> None:
        store = SQLiteStateStore(self.database_path)
        with self.assertRaises(ValueError):
            store.claim_message("key", received_at=datetime(2026, 7, 20, 1, 0))


if __name__ == "__main__":
    unittest.main()
