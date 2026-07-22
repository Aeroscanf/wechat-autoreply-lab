"""Safe first-run migration from version-two SQLite state."""

from __future__ import annotations

import shutil
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from wechat_autoreply.desktop.paths import ApplicationPaths
from wechat_autoreply.infrastructure.console_store import SQLiteConsoleStore


@dataclass(frozen=True, slots=True)
class MigrationResult:
    status: str
    source: Path | None = None
    backup: Path | None = None
    detail: str | None = None


def bootstrap_application_data(
    paths: ApplicationPaths, *, require_migration_choice: bool = False
) -> MigrationResult:
    """Create safe state or migrate the first valid conventional legacy database."""

    paths.ensure()
    if paths.database_path.exists():
        try:
            _validate_sqlite(paths.database_path)
            SQLiteConsoleStore(paths.database_path)
        except (OSError, sqlite3.Error) as error:
            return _recover_corrupt_target(paths, error)
        return MigrationResult(status="target_exists")
    source = find_legacy_database(paths)
    if source is None:
        if require_migration_choice:
            return MigrationResult(status="needs_migration_choice")
        SQLiteConsoleStore(paths.database_path)
        return MigrationResult(status="started_fresh")
    return migrate_legacy_database(paths, source)


def initialize_fresh_database(paths: ApplicationPaths) -> MigrationResult:
    """Create the empty, fail-closed configuration after the user declines migration."""

    paths.ensure()
    SQLiteConsoleStore(paths.database_path)
    return MigrationResult(status="started_fresh")


def find_legacy_database(paths: ApplicationPaths) -> Path | None:
    """Look only in conventional local locations; never scan arbitrary disks."""

    candidates = (
        Path.cwd() / "data" / "wechat_autoreply.db",
        Path(sys.executable).resolve().parent / "data" / "wechat_autoreply.db",
        paths.application_directory / "data" / "wechat_autoreply.db",
    )
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen or resolved == paths.database_path.resolve():
            continue
        seen.add(resolved)
        if resolved.is_file():
            return resolved
    return None


def migrate_legacy_database(paths: ApplicationPaths, source: str | Path) -> MigrationResult:
    """Copy, back up, and validate one legacy database without touching its source."""

    paths.ensure()
    source_path = Path(source).resolve()
    if not source_path.is_file():
        return MigrationResult(status="source_missing", source=source_path)
    if paths.database_path.exists():
        return MigrationResult(status="target_exists", source=source_path)
    try:
        _validate_sqlite(source_path)
    except (OSError, sqlite3.Error) as error:
        SQLiteConsoleStore(paths.database_path)
        return MigrationResult(
            status="source_invalid",
            source=source_path,
            detail=type(error).__name__,
        )

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = paths.backups_directory / f"wechat_autoreply-v2-{timestamp}.db"
    try:
        shutil.copy2(source_path, backup_path)
        shutil.copy2(source_path, paths.database_path)
        _validate_sqlite(paths.database_path)
        SQLiteConsoleStore(paths.database_path)
    except (OSError, sqlite3.Error) as error:
        if paths.database_path.exists():
            paths.database_path.unlink()
        SQLiteConsoleStore(paths.database_path)
        return MigrationResult(
            status="migration_failed",
            source=source_path,
            backup=backup_path if backup_path.exists() else None,
            detail=type(error).__name__,
        )
    return MigrationResult(status="migrated", source=source_path, backup=backup_path)


def _validate_sqlite(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        [result] = connection.execute("PRAGMA integrity_check").fetchone()
        if result != "ok":
            raise sqlite3.DatabaseError("integrity_check failed")
    finally:
        connection.close()


def _recover_corrupt_target(paths: ApplicationPaths, error: Exception) -> MigrationResult:
    """Preserve a broken v3 target before replacing it with fail-closed defaults."""

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = paths.backups_directory / f"wechat_autoreply-corrupt-{timestamp}.db"
    try:
        shutil.copy2(paths.database_path, backup_path)
        paths.database_path.unlink()
        SQLiteConsoleStore(paths.database_path)
    except (OSError, sqlite3.Error) as recovery_error:
        return MigrationResult(
            status="target_corrupt_unrecovered",
            source=paths.database_path,
            backup=backup_path if backup_path.exists() else None,
            detail=type(recovery_error).__name__,
        )
    return MigrationResult(
        status="target_corrupt_recovered",
        source=paths.database_path,
        backup=backup_path,
        detail=type(error).__name__,
    )


__all__ = [
    "MigrationResult",
    "bootstrap_application_data",
    "find_legacy_database",
    "initialize_fresh_database",
    "migrate_legacy_database",
]
