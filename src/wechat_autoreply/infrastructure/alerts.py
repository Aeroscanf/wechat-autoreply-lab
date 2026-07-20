"""Local-only failure alerts with no outbound chat side effect."""

from __future__ import annotations

import logging


class LocalAlert:
    """Emit actionable local diagnostics; adapters must never use this to chat."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger("wechat_autoreply.alert")

    def notify(self, message: str) -> None:
        self._logger.error("LOCAL ALERT: %s", message)
