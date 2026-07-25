from __future__ import annotations

from threading import Event
from types import SimpleNamespace

from wechat_autoreply.application.runner import LocalRuntimeRunner
from wechat_autoreply.infrastructure.control import RuntimeControl


class RecordingRuntime:
    def __init__(self, observed: Event) -> None:
        self.observed = observed
        self.settings = SimpleNamespace(
            runtime=SimpleNamespace(poll_interval_seconds=0.01),
        )

    def run_once(self) -> None:
        self.observed.set()

    def close(self) -> None:
        self.closed = True


def test_runner_allows_one_worker_and_pauses_before_stop(tmp_path) -> None:
    observed = Event()
    control = RuntimeControl(tmp_path / "control.json")
    runtime = RecordingRuntime(observed)
    runtime.closed = False
    runner = LocalRuntimeRunner(lambda: runtime, control)

    assert runner.start()
    assert not runner.start()
    assert observed.wait(timeout=1)
    assert runner.status().running

    assert runner.stop()
    assert runner.status().paused
    assert runtime.closed
