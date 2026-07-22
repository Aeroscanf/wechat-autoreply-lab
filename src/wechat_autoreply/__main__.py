"""Launch the desktop app by default; retain subcommands for maintenance."""

import sys

from wechat_autoreply.cli import main as cli_main

if __name__ == "__main__":  # pragma: no cover - exercised through CLI
    if len(sys.argv) == 1:
        from wechat_autoreply.desktop.app import main as gui_main

        raise SystemExit(gui_main())
    raise SystemExit(cli_main())
