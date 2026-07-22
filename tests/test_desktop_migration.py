from __future__ import annotations

import sqlite3
from pathlib import Path

from wechat_autoreply.desktop.migration import (
    bootstrap_application_data,
    migrate_legacy_database,
)
from wechat_autoreply.desktop.paths import ApplicationPaths
from wechat_autoreply.infrastructure.console_store import SQLiteConsoleStore


def test_paths_create_the_portable_data_layout(tmp_path) -> None:
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")

    paths.ensure()

    assert paths.database_path.parent == paths.data_directory
    assert paths.backups_directory.is_dir()
    assert paths.logs_directory.is_dir()
    assert paths.temporary_directory.is_dir()


def test_default_path_targets_the_portable_d_drive_location(monkeypatch) -> None:
    monkeypatch.delenv("WECHAT_AUTOREPLY_DATA_DIR", raising=False)

    assert str(ApplicationPaths.default().data_directory) == r"D:\WeChatAutoReplyLab\data"


def test_migration_copies_legacy_database_and_keeps_source(tmp_path) -> None:
    source = tmp_path / "v2" / "wechat_autoreply.db"
    source.parent.mkdir()
    old_store = SQLiteConsoleStore(source)
    old_store.replace_whitelist(["approved-chat"])
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")

    result = migrate_legacy_database(paths, source)

    assert result.status == "migrated"
    assert source.exists()
    assert result.backup is not None and result.backup.exists()
    assert SQLiteConsoleStore(paths.database_path).load_configuration().whitelist == (
        "approved-chat",
    )
    with sqlite3.connect(paths.database_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_invalid_legacy_database_falls_back_to_safe_empty_configuration(tmp_path) -> None:
    source = tmp_path / "broken.db"
    source.write_text("not a sqlite database", encoding="utf-8")
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")

    result = migrate_legacy_database(paths, source)

    assert result.status == "source_invalid"
    assert source.read_text(encoding="utf-8") == "not a sqlite database"
    configuration = SQLiteConsoleStore(paths.database_path).load_configuration()
    assert configuration.runtime.dry_run is True
    assert configuration.whitelist == ()


def test_bootstrap_can_defer_database_creation_for_first_run_choice(tmp_path, monkeypatch) -> None:
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")
    monkeypatch.setattr(
        "wechat_autoreply.desktop.migration.find_legacy_database",
        lambda _paths: None,
    )

    result = bootstrap_application_data(paths, require_migration_choice=True)

    assert result.status == "needs_migration_choice"
    assert not paths.database_path.exists()


def test_migration_rejects_existing_target_without_overwriting_it(tmp_path) -> None:
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")
    current_store = SQLiteConsoleStore(paths.database_path)
    current_store.replace_whitelist(["current-chat"])
    source = Path(tmp_path / "legacy.db")
    SQLiteConsoleStore(source).replace_whitelist(["legacy-chat"])

    result = migrate_legacy_database(paths, source)

    assert result.status == "target_exists"
    assert SQLiteConsoleStore(paths.database_path).load_configuration().whitelist == (
        "current-chat",
    )


def test_corrupt_target_is_backed_up_before_safe_defaults_are_created(tmp_path) -> None:
    paths = ApplicationPaths(tmp_path / "D" / "WeChatAutoReplyLab" / "data")
    paths.ensure()
    paths.database_path.write_text("corrupt", encoding="utf-8")

    result = bootstrap_application_data(paths)

    assert result.status == "target_corrupt_recovered"
    assert result.backup is not None
    assert result.backup.read_text(encoding="utf-8") == "corrupt"
    assert SQLiteConsoleStore(paths.database_path).load_configuration().runtime.dry_run is True
