from wechat_autoreply.cli import _build_parser, _load_dotenv, main
from wechat_autoreply.desktop.paths import ApplicationPaths


def test_pause_resume_and_status_commands(tmp_path, capsys) -> None:
    control_path = tmp_path / "control.json"

    assert main(["pause", "--control-path", str(control_path)]) == 0
    assert main(["status", "--control-path", str(control_path)]) == 0
    assert '"paused": true' in capsys.readouterr().out
    assert main(["resume", "--control-path", str(control_path)]) == 0
    assert main(["status", "--control-path", str(control_path)]) == 0
    assert '"paused": false' in capsys.readouterr().out


def test_dotenv_does_not_override_process_environment(tmp_path, monkeypatch) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("TEST_VALUE=from-file\n", encoding="utf-8")
    monkeypatch.setenv("TEST_VALUE", "from-shell")

    _load_dotenv(dotenv)

    assert __import__("os").environ["TEST_VALUE"] == "from-shell"


def test_diagnose_command_initializes_local_console_storage(tmp_path, capsys) -> None:
    assert (
        main(
            [
                "diagnose",
                "--database-path",
                str(tmp_path / "console.db"),
                "--control-path",
                str(tmp_path / "control.json"),
            ]
        )
        == 0
    )

    assert '"database": true' in capsys.readouterr().out


def test_maintenance_commands_default_to_portable_data_directory(monkeypatch) -> None:
    monkeypatch.delenv("WECHAT_AUTOREPLY_DATA_DIR", raising=False)

    args = _build_parser().parse_args(["diagnose"])

    assert args.database_path == str(ApplicationPaths.default().database_path)
    assert args.control_path == str(ApplicationPaths.default().control_path)


def test_compatibility_command_outputs_redacted_json(tmp_path, capsys, monkeypatch) -> None:
    report = {
        "compatible": True,
        "wechat_version": "4.1.2.3",
        "capabilities": {"active_mode": "polling_fallback", "fallback_reason": "no_callback"},
        "checks": {"send_attempted": False},
    }
    monkeypatch.setattr(
        "wechat_autoreply.application.console_service.OperationsService.compatibility_check",
        lambda _self, _conversation: report,
    )

    result = main(
        [
            "compat-check",
            "--database-path",
            str(tmp_path / "console.db"),
            "--control-path",
            str(tmp_path / "control.json"),
            "--json",
        ]
    )

    assert result == 0
    assert '"send_attempted": false' in capsys.readouterr().out
