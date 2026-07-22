"""Stable D-drive locations for the portable desktop application."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_DEFAULT_DATA_DIRECTORY = Path(r"D:\WeChatAutoReplyLab\data")


@dataclass(frozen=True, slots=True)
class ApplicationPaths:
    """All mutable application files live outside the executable bundle."""

    data_directory: Path

    @classmethod
    def default(cls) -> ApplicationPaths:
        configured = os.getenv("WECHAT_AUTOREPLY_DATA_DIR")
        return cls(Path(configured) if configured else _DEFAULT_DATA_DIRECTORY)

    @property
    def application_directory(self) -> Path:
        return self.data_directory.parent

    @property
    def database_path(self) -> Path:
        return self.data_directory / "wechat_autoreply.db"

    @property
    def control_path(self) -> Path:
        return self.data_directory / "runtime-control.json"

    @property
    def backups_directory(self) -> Path:
        return self.application_directory / "backups"

    @property
    def logs_directory(self) -> Path:
        return self.application_directory / "logs"

    @property
    def temporary_directory(self) -> Path:
        return self.application_directory / "tmp"

    def ensure(self) -> None:
        for path in (
            self.data_directory,
            self.backups_directory,
            self.logs_directory,
            self.temporary_directory,
        ):
            path.mkdir(parents=True, exist_ok=True)


__all__ = ["ApplicationPaths"]
