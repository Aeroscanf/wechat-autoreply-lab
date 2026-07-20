import json
from pathlib import Path

import pytest

from wechat_autoreply.config import ConfigurationError, load_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_example_configuration_loads_with_safe_defaults() -> None:
    settings = load_settings(
        PROJECT_ROOT / "config" / "settings.example.json",
        PROJECT_ROOT / "config" / "rules.example.json",
        PROJECT_ROOT / "config" / "notifications.example.json",
    )

    assert settings.runtime.dry_run is True
    assert settings.adapter.kind == "windows_wechat_ui"
    assert settings.reply.whitelist
    assert settings.notifications[0].target in settings.reply.whitelist


def test_notification_target_must_be_whitelisted(tmp_path) -> None:
    settings_path = tmp_path / "settings.json"
    rules_path = tmp_path / "rules.json"
    notifications_path = tmp_path / "notifications.json"
    settings_path.write_text(
        (PROJECT_ROOT / "config" / "settings.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    rules_path.write_text(
        (PROJECT_ROOT / "config" / "rules.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    notifications = json.loads(
        (PROJECT_ROOT / "config" / "notifications.example.json").read_text(encoding="utf-8")
    )
    notifications["notifications"][0]["target"] = "not-whitelisted"
    notifications_path.write_text(json.dumps(notifications, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ConfigurationError, match="not allowlisted"):
        load_settings(settings_path, rules_path, notifications_path)
