"""Command-line control surface for the local, fail-closed assistant."""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.adapters.windows_wechat import (
    WindowsWeChatAdapter,
    WindowsWeChatSettings,
)
from wechat_autoreply.application.console_service import OperationsService
from wechat_autoreply.application.runtime import AutoReplyRuntime, require_live_send_opt_in
from wechat_autoreply.config import ConfigurationError, load_settings
from wechat_autoreply.desktop.paths import ApplicationPaths
from wechat_autoreply.infrastructure.control import RuntimeControl


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a conventional process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    try:
        if args.command == "pause":
            RuntimeControl(args.control_path).set_paused(True)
            print("自动回复已暂停。")
            return 0
        if args.command == "resume":
            RuntimeControl(args.control_path).set_paused(False)
            print("自动回复已恢复；请确认仍处于 dry_run。")
            return 0
        if args.command == "status":
            paused = RuntimeControl(args.control_path).is_paused()
            print(json.dumps({"paused": paused}, ensure_ascii=False))
            return 0
        if args.command == "gui":
            from wechat_autoreply.desktop.app import main as gui_main

            return gui_main()
        if args.command == "import-legacy":
            service = OperationsService(
                database_path=args.database_path,
                control_path=args.control_path,
            )
            service.import_legacy(
                settings_path=args.settings,
                rules_path=args.rules,
                notifications_path=args.notifications,
            )
            print("已导入第一版 JSON 配置；运行器保持暂停。")
            return 0
        if args.command == "diagnose":
            service = OperationsService(
                database_path=args.database_path,
                control_path=args.control_path,
            )
            print(json.dumps(service.health(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "compat-check":
            service = OperationsService(
                database_path=args.database_path,
                control_path=args.control_path,
            )
            report = service.compatibility_check(args.conversation)
            rendered = json.dumps(report, ensure_ascii=False, indent=2)
            if args.output:
                Path(args.output).write_text(rendered + "\n", encoding="utf-8")
            if args.json_output:
                print(rendered)
            else:
                _print_compatibility_report(report)
            return 0 if report["compatible"] else 1
        return _run(args)
    except (ConfigurationError, ValueError) as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        print("\n已安全停止。")
        return 0
    return 2  # pragma: no cover - argparse and branches always return earlier


def _run(args: argparse.Namespace) -> int:
    _load_dotenv(args.env_file)
    settings = load_settings(args.settings, args.rules, args.notifications)
    if args.adapter is not None:
        settings = replace(settings, adapter=replace(settings.adapter, kind=args.adapter))
    require_live_send_opt_in(settings)
    adapter = _build_adapter(settings)
    runtime = AutoReplyRuntime(
        settings=settings,
        adapter=adapter,
        control=RuntimeControl(args.control_path),
    )
    if args.once:
        try:
            _print_cycle(runtime.run_once())
            return 0
        finally:
            runtime.close()

    print("本地助手已启动。按 Ctrl+C 停止；使用 `pause` 命令可立即暂停后续发送。")
    try:
        while True:
            _print_cycle(runtime.run_once())
            time.sleep(settings.runtime.poll_interval_seconds)
    finally:
        runtime.close()


def _build_adapter(settings):
    if settings.adapter.kind == "fake":
        return InMemoryChatAdapter()
    if settings.adapter.kind == "windows_wechat_ui":
        return WindowsWeChatAdapter(
            WindowsWeChatSettings(
                window_title=settings.adapter.window_title,
                whitelist=settings.reply.whitelist,
                enable_live_send=not settings.runtime.dry_run,
            )
        )
    raise ConfigurationError(f"unsupported adapter kind: {settings.adapter.kind}")


def _print_cycle(result) -> None:
    print(
        json.dumps(
            {
                "paused": result.paused,
                "reply_outcomes": [item.outcome for item in result.replies],
                "notification_outcomes": [item.status for item in result.notifications],
            },
            ensure_ascii=False,
        )
    )


def _print_compatibility_report(report: dict[str, object]) -> None:
    capabilities = report["capabilities"]
    checks = report["checks"]
    print(f"WeChat 4.1 compatibility: {'PASS' if report['compatible'] else 'FAIL'}")
    print(f"WeChat version: {report['wechat_version'] or 'unknown'}")
    print(f"Receive mode: {capabilities['active_mode']}")
    if capabilities.get("fallback_reason"):
        print(f"Fallback: {capabilities['fallback_reason']}")
    for name, value in checks.items():
        print(f"{name}: {value}")


def _load_dotenv(path: str | Path) -> None:
    """Load uncomplicated local KEY=VALUE pairs without overwriting the shell."""

    source = Path(path)
    if not source.exists():
        return
    try:
        lines = source.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise ConfigurationError(f"cannot read environment file: {source}") from error
    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not separator or not key or not key.replace("_", "").isalnum():
            raise ConfigurationError(f"invalid environment entry in {source}:{number}")
        if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wechat-autoreply",
        description="Experimental local WeChat desktop assistant (dry-run by default).",
    )
    parser.add_argument("--verbose", action="store_true", help="show diagnostic logs")
    subparsers = parser.add_subparsers(dest="command", required=True)
    application_paths = ApplicationPaths.default()

    run = subparsers.add_parser("run", help="run one or more local poll cycles")
    run.add_argument("--settings", default="config/settings.json")
    run.add_argument("--rules", default="config/rules.json")
    run.add_argument("--notifications", default="config/notifications.json")
    run.add_argument("--env-file", default=".env")
    run.add_argument("--control-path", default=str(application_paths.control_path))
    run.add_argument("--adapter", choices=("fake", "windows_wechat_ui"))
    run.add_argument("--once", action="store_true", help="run a single safe cycle")

    for command, help_text in (
        ("pause", "pause all future replies and notifications"),
        ("resume", "resume after manual verification"),
        ("status", "show local paused state"),
    ):
        subparser = subparsers.add_parser(command, help=help_text)
        subparser.add_argument("--control-path", default=str(application_paths.control_path))
    subparsers.add_parser("gui", help="start the native desktop control application")

    legacy = subparsers.add_parser(
        "import-legacy", help="import first-version JSON configuration into SQLite"
    )
    legacy.add_argument("--settings", default="config/settings.json")
    legacy.add_argument("--rules", default="config/rules.json")
    legacy.add_argument("--notifications", default="config/notifications.json")
    legacy.add_argument("--database-path", default=str(application_paths.database_path))
    legacy.add_argument("--control-path", default=str(application_paths.control_path))

    diagnose = subparsers.add_parser("diagnose", help="show local configuration health")
    diagnose.add_argument("--database-path", default=str(application_paths.database_path))
    diagnose.add_argument("--control-path", default=str(application_paths.control_path))
    compatibility = subparsers.add_parser(
        "compat-check",
        help="run a zero-send WeChat 4.1 compatibility check",
    )
    compatibility.add_argument("--database-path", default=str(application_paths.database_path))
    compatibility.add_argument("--control-path", default=str(application_paths.control_path))
    compatibility.add_argument(
        "--conversation",
        help="optional exact allowlisted conversation for the visible deep check",
    )
    compatibility.add_argument("--json", action="store_true", dest="json_output")
    compatibility.add_argument("--output", help="explicit path for a redacted JSON report")
    return parser
