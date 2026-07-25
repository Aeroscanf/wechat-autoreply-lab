"""A small single-owner command queue for desktop UI automation."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from queue import Queue
from threading import Lock, Thread, get_ident
from typing import Any


class AdapterQueueClosed(RuntimeError):
    """Raised when work is submitted after the UI queue has stopped."""


class AdapterCommandTimeout(TimeoutError):
    """Raised when a desktop UI command does not complete in time."""


@dataclass(slots=True)
class _Command:
    operation: Callable[[], Any] | None
    future: Future[Any]


class SerializedUiQueue:
    """Execute every submitted desktop operation on one dedicated thread."""

    def __init__(self, *, timeout_seconds: float = 10.0) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self._commands: Queue[_Command] = Queue()
        self._state_lock = Lock()
        self._closed = False
        self._owner_ident: int | None = None
        self._thread = Thread(
            target=self._run,
            name="wechat-ui-adapter",
            daemon=True,
        )
        self._thread.start()

    @property
    def owner_ident(self) -> int | None:
        return self._owner_ident

    def submit(self, operation: Callable[[], Any], *, timeout_seconds: float | None = None) -> Any:
        if get_ident() == self._owner_ident:
            return operation()
        with self._state_lock:
            if self._closed:
                raise AdapterQueueClosed("desktop adapter queue is closed")
            future: Future[Any] = Future()
            self._commands.put(_Command(operation, future))
        try:
            return future.result(timeout=timeout_seconds or self.timeout_seconds)
        except TimeoutError as error:
            raise AdapterCommandTimeout("desktop adapter command timed out") from error

    def close(self, *, timeout_seconds: float | None = None) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            future: Future[Any] = Future()
            self._commands.put(_Command(None, future))
        self._thread.join(timeout_seconds or self.timeout_seconds)
        if self._thread.is_alive():
            raise AdapterCommandTimeout("desktop adapter queue did not stop")

    def _run(self) -> None:
        self._owner_ident = get_ident()
        while True:
            command = self._commands.get()
            if command.operation is None:
                command.future.set_result(None)
                return
            if command.future.set_running_or_notify_cancel():
                try:
                    command.future.set_result(command.operation())
                except BaseException as error:
                    command.future.set_exception(error)
