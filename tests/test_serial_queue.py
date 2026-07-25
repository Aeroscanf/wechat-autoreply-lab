from __future__ import annotations

from threading import Event, get_ident

import pytest

from wechat_autoreply.adapters.serial_queue import (
    AdapterCommandTimeout,
    AdapterQueueClosed,
    SerializedUiQueue,
)


def test_serial_queue_owns_one_thread_and_rejects_work_after_close() -> None:
    queue = SerializedUiQueue(timeout_seconds=1)

    first = queue.submit(get_ident)
    second = queue.submit(get_ident)
    queue.close()

    assert first == second
    assert first != get_ident()
    with pytest.raises(AdapterQueueClosed):
        queue.submit(lambda: None)


def test_serial_queue_reports_command_timeout_and_can_still_close() -> None:
    release = Event()
    queue = SerializedUiQueue(timeout_seconds=0.01)

    with pytest.raises(AdapterCommandTimeout):
        queue.submit(lambda: release.wait(1))

    release.set()
    queue.close(timeout_seconds=1)
