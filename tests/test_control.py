from wechat_autoreply.infrastructure.control import RuntimeControl


def test_runtime_control_defaults_to_active_and_can_pause(tmp_path) -> None:
    control = RuntimeControl(tmp_path / "runtime-control.json")

    assert control.is_paused() is False
    control.set_paused(True)
    assert control.is_paused() is True
    control.set_paused(False)
    assert control.is_paused() is False


def test_runtime_control_fails_closed_for_corrupt_state(tmp_path) -> None:
    path = tmp_path / "runtime-control.json"
    path.write_text("not json", encoding="utf-8")

    assert RuntimeControl(path).is_paused() is True
