from zoneinfo import ZoneInfo

from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.application.runtime import AutoReplyRuntime, require_live_send_opt_in
from wechat_autoreply.config import (
    AdapterSettings,
    AppSettings,
    LLMSettings,
    ReplySettings,
    RuntimeSettings,
    StorageSettings,
)
from wechat_autoreply.domain.models import InboundMessage
from wechat_autoreply.infrastructure.control import RuntimeControl


def _settings(tmp_path, *, dry_run=True, notifications=()):
    return AppSettings(
        runtime=RuntimeSettings(
            dry_run=dry_run,
            timezone=ZoneInfo("Asia/Shanghai"),
            poll_interval_seconds=1,
        ),
        adapter=AdapterSettings(kind="fake", window_title="fake"),
        reply=ReplySettings(
            whitelist=("Test",),
            cooldown_seconds=0,
            default_reply="ack",
            max_reply_characters=400,
            rules=(),
        ),
        llm=LLMSettings(
            enabled=False,
            api_key_env="KEY",
            base_url_env="BASE",
            model_env="MODEL",
        ),
        storage=StorageSettings(database_path=tmp_path / "state.sqlite", audit_retention_days=7),
        notifications=notifications,
    )


def test_runtime_pauses_all_work(tmp_path) -> None:
    control = RuntimeControl(tmp_path / "control.json")
    control.set_paused(True)
    runtime = AutoReplyRuntime(
        settings=_settings(tmp_path),
        adapter=InMemoryChatAdapter([InboundMessage(conversation="Test", text="hello")]),
        control=control,
    )

    result = runtime.run_once()

    assert result.paused is True
    assert result.replies == ()


def test_runtime_dry_runs_reply(tmp_path) -> None:
    adapter = InMemoryChatAdapter([InboundMessage(conversation="Test", text="hello")])
    runtime = AutoReplyRuntime(
        settings=_settings(tmp_path),
        adapter=adapter,
        control=RuntimeControl(tmp_path / "control.json"),
    )

    result = runtime.run_once()

    assert result.paused is False
    assert result.replies[0].outcome == "dry_run"
    assert len(adapter.dry_run_attempts) == 1


def test_live_send_requires_explicit_environment_opt_in(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path, dry_run=False)
    monkeypatch.delenv("WECHAT_AUTOREPLY_ALLOW_LIVE_SEND", raising=False)

    try:
        require_live_send_opt_in(settings)
    except Exception as error:
        assert "WECHAT_AUTOREPLY_ALLOW_LIVE_SEND" in str(error)
    else:  # pragma: no cover - gives a better failure message than bare assert
        raise AssertionError("live send should require explicit opt-in")
