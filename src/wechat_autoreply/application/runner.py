"""Single-owner background runner for the local control console."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from threading import Event, RLock, Thread
from typing import Protocol

from wechat_autoreply.infrastructure.control import RuntimeControl

LOGGER = logging.getLogger(__name__)


class _CycleRuntime(Protocol):
    settings: object

    def run_once(self) -> object: ...


@dataclass(frozen=True, slots=True)
class RunnerStatus:
    running: bool
    paused: bool
    last_cycle_at: str | None
    last_error: str | None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class LocalRuntimeRunner:
    """Own at most one local polling thread and fail closed on runner errors."""

    def __init__(self, factory: Callable[[], _CycleRuntime], control: RuntimeControl) -> None:
        self._factory = factory
        self._control = control
        self._lock = RLock()
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._last_cycle_at: datetime | None = None
        self._last_error: str | None = None

    def start(self) -> bool:
        """Start exactly one worker, returning false when it is already alive."""

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._last_error = None
            self._control.set_paused(False)
            self._thread = Thread(target=self._run, name="wechat-autoreply-runner", daemon=True)
            self._thread.start()
            return True

    def stop(self, *, timeout_seconds: float = 5.0) -> bool:
        """Pause before requesting shutdown, so no later cycle may send."""

        self._control.set_paused(True)
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                return False
            self._stop_event.set()
        thread.join(timeout=timeout_seconds)
        return True

    def pause(self) -> None:
        self._control.set_paused(True)

    def resume(self) -> None:
        self._control.set_paused(False)

    def reconfigure(self) -> None:
        """Stop and leave the runtime paused before any configuration write."""

        self.stop()
        self._control.set_paused(True)

    def status(self) -> RunnerStatus:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            last_cycle = self._last_cycle_at
            last_error = self._last_error
        return RunnerStatus(
            running=running,
            paused=self._control.is_paused(),
            last_cycle_at=last_cycle.isoformat() if last_cycle else None,
            last_error=last_error,
        )

    def _run(self) -> None:
        runtime: _CycleRuntime | None = None
        try:
            runtime = self._factory()
            interval = float(runtime.settings.runtime.poll_interval_seconds)
            while not self._stop_event.is_set():
                runtime.run_once()
                with self._lock:
                    self._last_cycle_at = datetime.now(UTC)
                self._stop_event.wait(interval)
        except Exception as error:
            LOGGER.exception("local runtime stopped after an unexpected error")
            self._control.set_paused(True)
            with self._lock:
                self._last_error = type(error).__name__
        finally:
            if runtime is not None:
                close = getattr(runtime, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        LOGGER.exception("local runtime adapter cleanup failed")
            with self._lock:
                self._thread = None


__all__ = ["LocalRuntimeRunner", "RunnerStatus"]
