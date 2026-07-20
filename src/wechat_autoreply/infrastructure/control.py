"""A local pause switch shared by the worker process and CLI commands."""

from __future__ import annotations

import json
from pathlib import Path


class RuntimeControl:
    """Persist only an explicit paused state; defaults always fail closed."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def is_paused(self) -> bool:
        if not self.path.exists():
            return False
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # An unreadable control file must stop automatic delivery.
            return True
        return not isinstance(payload, dict) or payload.get("paused") is not False

    def set_paused(self, paused: bool) -> None:
        if not isinstance(paused, bool):
            raise TypeError("paused must be a boolean")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps({"paused": paused}, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        temporary.replace(self.path)
