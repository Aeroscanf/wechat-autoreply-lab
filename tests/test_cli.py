from wechat_autoreply.cli import _load_dotenv, main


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
