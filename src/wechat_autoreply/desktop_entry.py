"""PyInstaller entry point for the native desktop executable."""

from wechat_autoreply.desktop.app import main

if __name__ == "__main__":  # pragma: no cover - exercised by the packaged executable
    raise SystemExit(main())
