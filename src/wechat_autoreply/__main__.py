"""Module entry point for ``python -m wechat_autoreply``."""

from wechat_autoreply.cli import main

if __name__ == "__main__":  # pragma: no cover - exercised through CLI
    raise SystemExit(main())
