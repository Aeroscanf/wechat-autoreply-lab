from __future__ import annotations

import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from wechat_autoreply.infrastructure.scheduler import (
    CronExpression,
    ScheduleConfigurationError,
    due_notifications,
    parse_scheduled_notifications,
    run_due_notifications,
    schedule_slot_for,
)
from wechat_autoreply.infrastructure.storage import SQLiteStateStore

UTC = UTC
SHANGHAI = ZoneInfo("Asia/Shanghai")


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = TemporaryDirectory()
        self.database_path = Path(self.temp_directory.name) / "state.sqlite3"

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def _notification(self):
        return parse_scheduled_notifications(
            {
                "notifications": [
                    {
                        "id": "weekday-greeting",
                        "target": "测试联系人",
                        "message": "早上好",
                        "cron": "0 9 * * 1-5",
                        "timezone": "Asia/Shanghai",
                    }
                ]
            },
            allowed_targets={"测试联系人"},
        )[0]

    def test_cron_matches_weekdays_using_cron_day_numbers(self) -> None:
        cron = CronExpression.parse("0 9 * * 1-5")
        monday = datetime(2026, 7, 20, 9, 0, tzinfo=SHANGHAI)
        sunday = datetime(2026, 7, 19, 9, 0, tzinfo=SHANGHAI)

        self.assertTrue(cron.matches(monday))
        self.assertFalse(cron.matches(sunday))
        self.assertEqual(cron.next_after(datetime(2026, 7, 20, 8, 59, tzinfo=SHANGHAI)), monday)

    def test_parser_rejects_unallowlisted_target_and_duplicate_ids(self) -> None:
        with self.assertRaises(ScheduleConfigurationError):
            parse_scheduled_notifications(
                [{"id": "one", "target": "陌生人", "message": "x", "cron": "0 9 * * *"}],
                allowed_targets={"测试联系人"},
            )
        with self.assertRaises(ScheduleConfigurationError):
            parse_scheduled_notifications(
                [
                    {"id": "same", "target": "测试联系人", "message": "x", "cron": "0 9 * * *"},
                    {"id": "same", "target": "测试联系人", "message": "y", "cron": "0 10 * * *"},
                ]
            )

    def test_due_notifications_uses_each_schedule_timezone_and_minute(self) -> None:
        notification = self._notification()
        now = datetime(2026, 7, 20, 1, 0, 45, tzinfo=UTC)  # 09:00:45 in Shanghai

        self.assertEqual(due_notifications([notification], now=now), [notification])
        self.assertEqual(
            schedule_slot_for(notification, now),
            datetime(2026, 7, 20, 1, 0, tzinfo=UTC),
        )

    def test_runner_sends_once_then_reports_already_claimed(self) -> None:
        store = SQLiteStateStore(self.database_path)
        notification = self._notification()
        now = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)
        sent: list[tuple[str, str]] = []

        def sender(target: str, text: str) -> None:
            sent.append((target, text))

        first = run_due_notifications([notification], store, sender, now=now, dry_run=False)
        second = run_due_notifications([notification], store, sender, now=now, dry_run=False)

        self.assertEqual(sent, [("测试联系人", "早上好")])
        self.assertEqual(first[0].status, "sent")
        self.assertEqual(second[0].status, "already_claimed")
        run = store.get_notification_run("weekday-greeting", now)
        self.assertIsNotNone(run)
        self.assertEqual(run.status, "sent")

    def test_runner_records_failure_without_retrying(self) -> None:
        store = SQLiteStateStore(self.database_path)
        notification = self._notification()
        now = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)
        calls = 0

        def fail_send(_target: str, _text: str) -> None:
            nonlocal calls
            calls += 1
            raise ConnectionError("desktop unavailable")

        first = run_due_notifications([notification], store, fail_send, now=now, dry_run=False)
        second = run_due_notifications([notification], store, fail_send, now=now, dry_run=False)

        self.assertEqual(calls, 1)
        self.assertEqual(first[0].status, "failed")
        self.assertEqual(first[0].error_code, "ConnectionError")
        self.assertEqual(second[0].status, "already_claimed")
        run = store.get_notification_run("weekday-greeting", now)
        self.assertIsNotNone(run)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.error_code, "ConnectionError")

    def test_dry_run_never_calls_sender(self) -> None:
        store = SQLiteStateStore(self.database_path)
        notification = self._notification()
        now = datetime(2026, 7, 20, 1, 0, tzinfo=UTC)

        result = run_due_notifications(
            [notification], store, lambda *_args: self.fail("sender must not run"), now=now
        )

        self.assertEqual(result[0].status, "dry_run")
        self.assertEqual(store.get_notification_run("weekday-greeting", now).status, "dry_run")


if __name__ == "__main__":
    unittest.main()
