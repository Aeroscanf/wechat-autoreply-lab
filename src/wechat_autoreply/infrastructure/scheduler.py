"""Dependency-free parsing and at-most-once execution for notifications."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .storage import stable_hash


class ScheduleConfigurationError(ValueError):
    """Raised when a notification schedule cannot be parsed safely."""


@dataclass(frozen=True, slots=True)
class _CronField:
    values: frozenset[int]
    is_wildcard: bool

    def matches(self, value: int) -> bool:
        return value in self.values


@dataclass(frozen=True, slots=True)
class CronExpression:
    """A five-field cron expression (minute, hour, DOM, month, DOW).

    Supports ``*``, numbers, comma-separated lists, ranges, and ``/step``.
    Day-of-week uses cron's conventional numbering: Sunday is 0 and Monday is
    1.  When both day-of-month and day-of-week are restricted, either one may
    match, following common cron behaviour.
    """

    minute: _CronField
    hour: _CronField
    day_of_month: _CronField
    month: _CronField
    day_of_week: _CronField
    source: str

    @classmethod
    def parse(cls, expression: str) -> CronExpression:
        if not isinstance(expression, str) or not expression.strip():
            raise ScheduleConfigurationError("cron must be a non-blank string")
        fields = expression.split()
        if len(fields) != 5:
            raise ScheduleConfigurationError(
                "cron must have five fields: minute hour day-of-month month day-of-week"
            )
        try:
            return cls(
                minute=_parse_cron_field(fields[0], "minute", 0, 59),
                hour=_parse_cron_field(fields[1], "hour", 0, 23),
                day_of_month=_parse_cron_field(fields[2], "day-of-month", 1, 31),
                month=_parse_cron_field(fields[3], "month", 1, 12),
                day_of_week=_parse_cron_field(fields[4], "day-of-week", 0, 6),
                source=" ".join(fields),
            )
        except ScheduleConfigurationError:
            raise
        except ValueError as error:
            raise ScheduleConfigurationError(str(error)) from error

    def matches(self, moment: datetime) -> bool:
        """Return whether an aware local timestamp belongs to this schedule."""

        _require_aware(moment, "moment")
        basic_match = (
            self.minute.matches(moment.minute)
            and self.hour.matches(moment.hour)
            and self.month.matches(moment.month)
        )
        if not basic_match:
            return False

        day_of_month_match = self.day_of_month.matches(moment.day)
        # datetime.weekday(): Monday=0 … Sunday=6; cron: Sunday=0 … Saturday=6.
        cron_day_of_week = (moment.weekday() + 1) % 7
        day_of_week_match = self.day_of_week.matches(cron_day_of_week)

        if self.day_of_month.is_wildcard and self.day_of_week.is_wildcard:
            return True
        if self.day_of_month.is_wildcard:
            return day_of_week_match
        if self.day_of_week.is_wildcard:
            return day_of_month_match
        return day_of_month_match or day_of_week_match

    def next_after(self, moment: datetime, *, max_lookahead_days: int = 366 * 5) -> datetime:
        """Find the next matching minute, preserving ``moment``'s timezone.

        The helper is intended for diagnostics and local scheduling previews;
        execution itself should call :func:`due_notifications` on each poll.
        """

        _require_aware(moment, "moment")
        if isinstance(max_lookahead_days, bool) or max_lookahead_days < 1:
            raise ValueError("max_lookahead_days must be a positive integer")
        if not isinstance(max_lookahead_days, int):
            raise TypeError("max_lookahead_days must be an integer")

        candidate = moment.replace(second=0, microsecond=0) + timedelta(minutes=1)
        remaining_minutes = max_lookahead_days * 24 * 60
        for _ in range(remaining_minutes):
            if self.matches(candidate):
                return candidate
            candidate += timedelta(minutes=1)
        raise ValueError(
            f"no matching time found within {max_lookahead_days} days for {self.source!r}"
        )


@dataclass(frozen=True, slots=True)
class ScheduledNotification:
    """One configured scheduled message, targeting an exact allowlisted title."""

    id: str
    target: str
    message: str
    cron: CronExpression
    timezone: ZoneInfo
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class NotificationExecutionResult:
    task_id: str
    target: str
    scheduled_for: datetime
    status: str
    error_code: str | None = None


class NotificationRunStore(Protocol):
    """Storage operations required by :func:`run_due_notifications`."""

    def claim_notification_run(self, task_id: str, scheduled_for: datetime) -> bool: ...

    def complete_notification_run(
        self,
        task_id: str,
        scheduled_for: datetime,
        status: str,
        *,
        error_code: str | None = None,
    ) -> Any: ...

    def record_audit(
        self,
        event_type: str,
        outcome: str,
        *,
        conversation_hash: str | None = None,
        message_hash: str | None = None,
        reason: str | None = None,
    ) -> Any: ...


def parse_scheduled_notifications(
    raw: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    allowed_targets: Iterable[str] | None = None,
    default_timezone: str = "Asia/Shanghai",
) -> list[ScheduledNotification]:
    """Parse ``notifications`` config into validated schedules.

    A mapping input must contain a ``notifications`` list.  Each item requires
    ``id``, ``target``, ``message``, and ``cron``; ``timezone`` defaults to
    ``Asia/Shanghai`` and ``enabled`` defaults to true.  Passing
    ``allowed_targets`` makes target validation fail closed.
    """

    if isinstance(raw, Mapping):
        if "notifications" not in raw:
            raise ScheduleConfigurationError("config must contain a notifications list")
        raw_notifications = raw["notifications"]
    else:
        raw_notifications = raw

    if isinstance(raw_notifications, (str, bytes)) or not isinstance(raw_notifications, Sequence):
        raise ScheduleConfigurationError("notifications must be a list")
    if not isinstance(default_timezone, str) or not default_timezone.strip():
        raise ScheduleConfigurationError("default_timezone must be a non-blank string")

    allowlist = _normalise_allowlist(allowed_targets)
    seen_ids: set[str] = set()
    notifications: list[ScheduledNotification] = []
    for index, item in enumerate(raw_notifications):
        if not isinstance(item, Mapping):
            raise ScheduleConfigurationError(f"notifications[{index}] must be an object")
        task_id = _required_config_text(item, "id", index)
        target = _required_config_text(item, "target", index)
        message = _required_config_text(item, "message", index)
        cron_source = _required_config_text(item, "cron", index)
        if task_id in seen_ids:
            raise ScheduleConfigurationError(f"duplicate notification id: {task_id!r}")
        if allowlist is not None and target not in allowlist:
            raise ScheduleConfigurationError(
                f"notifications[{index}].target is not allowlisted: {target!r}"
            )

        timezone_name = item.get("timezone", default_timezone)
        if not isinstance(timezone_name, str) or not timezone_name.strip():
            raise ScheduleConfigurationError(
                f"notifications[{index}].timezone must be a non-blank string"
            )
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ScheduleConfigurationError(f"notifications[{index}].enabled must be a boolean")
        try:
            task_timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as error:
            raise ScheduleConfigurationError(
                f"notifications[{index}].timezone is unknown: {timezone_name!r}"
            ) from error

        notifications.append(
            ScheduledNotification(
                id=task_id,
                target=target,
                message=message,
                cron=CronExpression.parse(cron_source),
                timezone=task_timezone,
                enabled=enabled,
            )
        )
        seen_ids.add(task_id)
    return notifications


def due_notifications(
    notifications: Iterable[ScheduledNotification], *, now: datetime | None = None
) -> list[ScheduledNotification]:
    """Enumerate enabled notifications due in ``now``'s current minute.

    Missed schedule times are intentionally not replayed.  This avoids an
    application restart sending stale messages; duplicate polling within one
    minute is handled by the persistent run claim in the executor.
    """

    now = now or datetime.now(UTC)
    _require_aware(now, "now")
    due: list[ScheduledNotification] = []
    for notification in notifications:
        if not isinstance(notification, ScheduledNotification):
            raise TypeError("notifications must contain ScheduledNotification instances")
        local_now = now.astimezone(notification.timezone)
        if notification.enabled and notification.cron.matches(local_now):
            due.append(notification)
    return due


def schedule_slot_for(notification: ScheduledNotification, now: datetime) -> datetime:
    """Return the canonical UTC minute that identifies one task execution."""

    _require_aware(now, "now")
    local_now = now.astimezone(notification.timezone)
    return local_now.replace(second=0, microsecond=0).astimezone(UTC)


def run_due_notifications(
    notifications: Iterable[ScheduledNotification],
    store: NotificationRunStore,
    send: Callable[[str, str], Any],
    *,
    now: datetime | None = None,
    dry_run: bool = True,
) -> list[NotificationExecutionResult]:
    """Execute due schedules once, recording a no-retry terminal outcome.

    ``send`` receives ``(target, message)`` only after SQLite has atomically
    reserved the task/minute pair.  A send exception is recorded as ``failed``
    and is not retried automatically.  The result list includes previously
    claimed schedules as ``already_claimed`` so callers can expose a useful
    operational status without sending a duplicate.
    """

    if not callable(send):
        raise TypeError("send must be callable")
    if not isinstance(dry_run, bool):
        raise TypeError("dry_run must be a boolean")
    now = now or datetime.now(UTC)
    _require_aware(now, "now")

    results: list[NotificationExecutionResult] = []
    for notification in due_notifications(notifications, now=now):
        slot = schedule_slot_for(notification, now)
        if not store.claim_notification_run(notification.id, slot):
            results.append(
                NotificationExecutionResult(
                    task_id=notification.id,
                    target=notification.target,
                    scheduled_for=slot,
                    status="already_claimed",
                )
            )
            continue

        if dry_run:
            store.complete_notification_run(notification.id, slot, "dry_run")
            _record_notification_audit(store, notification, "dry_run")
            results.append(
                NotificationExecutionResult(
                    task_id=notification.id,
                    target=notification.target,
                    scheduled_for=slot,
                    status="dry_run",
                )
            )
            continue

        try:
            send(notification.target, notification.message)
        except Exception as error:
            error_code = type(error).__name__
            store.complete_notification_run(notification.id, slot, "failed", error_code=error_code)
            _record_notification_audit(store, notification, "failed", error_code)
            results.append(
                NotificationExecutionResult(
                    task_id=notification.id,
                    target=notification.target,
                    scheduled_for=slot,
                    status="failed",
                    error_code=error_code,
                )
            )
            continue

        store.complete_notification_run(notification.id, slot, "sent")
        _record_notification_audit(store, notification, "sent")
        results.append(
            NotificationExecutionResult(
                task_id=notification.id,
                target=notification.target,
                scheduled_for=slot,
                status="sent",
            )
        )
    return results


def _parse_cron_field(source: str, name: str, minimum: int, maximum: int) -> _CronField:
    if not source:
        raise ScheduleConfigurationError(f"{name} cannot be blank")
    values: set[int] = set()
    for component in source.split(","):
        if not component:
            raise ScheduleConfigurationError(f"invalid empty {name} list item")
        if component.count("/") > 1:
            raise ScheduleConfigurationError(f"invalid {name} step: {component!r}")
        if "/" in component:
            base, step_text = component.split("/", 1)
            if not step_text.isdigit() or int(step_text) < 1:
                raise ScheduleConfigurationError(f"invalid {name} step: {component!r}")
            step = int(step_text)
        else:
            base = component
            step = 1

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            range_parts = base.split("-")
            if len(range_parts) != 2:
                raise ScheduleConfigurationError(f"invalid {name} range: {component!r}")
            start = _parse_cron_number(range_parts[0], name, minimum, maximum)
            end = _parse_cron_number(range_parts[1], name, minimum, maximum)
            if start > end:
                raise ScheduleConfigurationError(f"invalid descending {name} range: {component!r}")
        else:
            start = _parse_cron_number(base, name, minimum, maximum)
            # ``N/step`` means every step from N through the field maximum.
            end = maximum if "/" in component else start

        values.update(range(start, end + 1, step))

    return _CronField(values=frozenset(values), is_wildcard=source == "*")


def _parse_cron_number(source: str, name: str, minimum: int, maximum: int) -> int:
    if not source.isdigit():
        raise ScheduleConfigurationError(f"invalid {name} value: {source!r}")
    value = int(source)
    if value < minimum or value > maximum:
        raise ScheduleConfigurationError(
            f"{name} value must be between {minimum} and {maximum}: {source!r}"
        )
    return value


def _normalise_allowlist(allowed_targets: Iterable[str] | None) -> frozenset[str] | None:
    if allowed_targets is None:
        return None
    if isinstance(allowed_targets, (str, bytes)):
        raise TypeError("allowed_targets must be an iterable of target strings")
    result: set[str] = set()
    for target in allowed_targets:
        if not isinstance(target, str) or not target.strip():
            raise ValueError("allowed_targets must contain non-blank strings")
        result.add(target)
    return frozenset(result)


def _required_config_text(item: Mapping[str, Any], key: str, index: int) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ScheduleConfigurationError(f"notifications[{index}].{key} must be a non-blank string")
    return value


def _require_aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _record_notification_audit(
    store: NotificationRunStore,
    notification: ScheduledNotification,
    outcome: str,
    error_code: str | None = None,
) -> None:
    # Never persist target titles or notification text in audit rows.
    store.record_audit(
        "scheduled_notification",
        outcome,
        conversation_hash=stable_hash(notification.target),
        message_hash=stable_hash(notification.message),
        reason=error_code,
    )
