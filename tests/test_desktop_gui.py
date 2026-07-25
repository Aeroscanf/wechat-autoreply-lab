from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QMessageBox

from wechat_autoreply.application.console_service import OperationsService
from wechat_autoreply.desktop.main_window import MainWindow
from wechat_autoreply.desktop.migration import bootstrap_application_data
from wechat_autoreply.desktop.paths import ApplicationPaths


def _window(tmp_path, qtbot, monkeypatch) -> MainWindow:
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "wechat_autoreply.desktop.migration.find_legacy_database",
        lambda _paths: None,
    )
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")
    migration = bootstrap_application_data(paths)
    service = OperationsService(
        database_path=paths.database_path,
        control_path=paths.control_path,
    )
    runtime = service.configuration()["runtime"]
    service.save_runtime(
        dry_run=True,
        timezone=runtime["timezone"],
        poll_interval_seconds=runtime["poll_interval_seconds"],
        adapter_kind="fake",
        window_title=runtime["window_title"],
        cooldown_seconds=runtime["cooldown_seconds"],
        default_reply=runtime["default_reply"],
        max_reply_characters=runtime["max_reply_characters"],
    )
    window = MainWindow(service=service, paths=paths, migration=migration)
    qtbot.addWidget(window)
    window.show()
    return window


def test_whitelist_and_rule_editing_are_persisted_without_sending(
    tmp_path, qtbot, monkeypatch
) -> None:
    window = _window(tmp_path, qtbot, monkeypatch)
    window.whitelist_input.setPlainText("approved-chat")
    window._save_whitelist()
    window.rule_name_input.setText("greeting")
    window.rule_priority_input.setValue(20)
    window.rule_keywords_input.setPlainText("hello")
    window.rule_reply_input.setPlainText("safe reply")
    window._save_rule()

    configuration = window.service.configuration()

    assert configuration["whitelist"] == ["approved-chat"]
    assert configuration["rules"][0]["name"] == "greeting"
    assert window.service.status()["runner"]["running"] is False


def test_simulation_does_not_start_runner_or_send(tmp_path, qtbot, monkeypatch) -> None:
    window = _window(tmp_path, qtbot, monkeypatch)
    window.whitelist_input.setPlainText("approved-chat")
    window._save_whitelist()
    window.rule_name_input.setText("greeting")
    window.rule_keywords_input.setPlainText("hello")
    window.rule_reply_input.setPlainText("safe reply")
    window._save_rule()
    window.simulation_conversation_input.setText("approved-chat")
    window.simulation_text_input.setPlainText("hello desktop")

    window._simulate()

    result = window.simulation_result.toPlainText()
    assert '"mode": "simulation"' in result
    assert '"sent": false' in result
    assert window.service.status()["runner"]["running"] is False


def test_close_hides_to_tray_and_explicit_exit_stops_runner(tmp_path, qtbot, monkeypatch) -> None:
    window = _window(tmp_path, qtbot, monkeypatch)
    window.whitelist_input.setPlainText("approved-chat")
    window._save_whitelist()
    assert window.service.start() is True

    window.close()

    assert window.isHidden()
    window.quit_safely()
    assert window.service.status()["runner"]["running"] is False


def test_minimize_hides_the_window_to_the_system_tray(tmp_path, qtbot, monkeypatch) -> None:
    window = _window(tmp_path, qtbot, monkeypatch)

    window.showMinimized()

    qtbot.waitUntil(window.isHidden)


def test_compatibility_check_runs_offscreen_and_displays_report(
    tmp_path, qtbot, monkeypatch
) -> None:
    window = _window(tmp_path, qtbot, monkeypatch)
    report = {
        "compatible": True,
        "wechat_version": "4.1.2.3",
        "capabilities": {"active_mode": "polling_fallback"},
        "checks": {"send_attempted": False},
    }
    monkeypatch.setattr(window.service, "compatibility_check", lambda _conversation: report)

    window._run_compatibility()

    qtbot.waitUntil(lambda: window._compatibility_thread is None)
    assert '"send_attempted": false' in window.compatibility_result.toPlainText()
    assert window.compatibility_button.isEnabled()
