# WeChat AutoReply Lab

`wechat-autoreply-lab` is an experimental Windows desktop utility for safely testing
automatic replies in consented WeChat conversations. It uses only visible desktop UI
automation; it is not an official WeChat integration and is not production customer
service software.

## Safety boundary

- Use only a dedicated test account and exact conversation titles that have explicitly
  consented to automatic replies.
- The desktop application starts in `dry_run=true`. It records a simulated send but
  never sends a WeChat message.
- The application refuses to start without a whitelist. Saving configuration stops and
  pauses the runner; starting again is always an explicit action.
- Do not use protocol reverse engineering, packet modification, hooks, injection, or
  bulk sending.
- Live sending remains a manual test-account decision. It requires `dry_run=false`,
  `WECHAT_AUTOREPLY_ALLOW_LIVE_SEND=I_UNDERSTAND_THE_RISK`, the Windows adapter, and
  successful dry-run verification in an unlocked Windows session.

## Desktop application

The application data directory is `D:\\WeChatAutoReplyLab\\data`. Its sibling
directories `backups`, `logs`, and `tmp` are created automatically. On first start it
looks for the version-two database at `data\\wechat_autoreply.db`, makes a timestamped
backup before copying it, and checks SQLite integrity. It never deletes or overwrites
the old database. If it cannot find one, the first-run wizard lets the user select it
or start with an empty safe configuration.

Install local development dependencies on Windows:

```powershell
python -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install -e ".[desktop,windows,dev]"
```

Start the Qt desktop application:

```powershell
python -m wechat_autoreply
# or
wechat-autoreply gui
```

Closing the main window hides it to the system tray. Use the tray's **Exit** command
to pause and stop the runner before closing the application.

The CLI remains available for maintenance and automation-safe operations:

```powershell
wechat-autoreply diagnose
wechat-autoreply import-legacy --settings config/settings.json --rules config/rules.json --notifications config/notifications.json
wechat-autoreply pause
wechat-autoreply resume
wechat-autoreply status
wechat-autoreply compat-check --json
wechat-autoreply compat-check --conversation "专用测试会话" --json
```

The desktop GUI has no network listener and does not connect to WeChat during startup
or its health check. Its simulation page only evaluates rules and optional model
fallbacks; it never reads or sends a WeChat message.

The diagnostics page reports adapter capabilities without attaching to WeChat.
An explicit WeChat 4.1 compatibility check pauses the runner and never calls the
send API. A deep check may visibly switch to an exact allowlisted test conversation,
reads only metadata for the report, and attempts to restore the previous chat.
`wxauto4 41.1.2` currently has no callback API, so
`polling_fallback / callback_api_unavailable` is the expected safe status.

## Container development

Docker is used only for dependency checks, unit tests, static checks, and Qt offscreen
tests. It does not mount model credentials, attach to WeChat, or build the Windows
executable.

Install Docker Desktop with its application and WSL data on drive D. Download the
official installer from [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/),
then run PowerShell as needed by the UAC prompt:

```powershell
.\\scripts\\install_docker_desktop_d_drive.ps1 -InstallerPath "D:\\DockerDesktop\\installer\\Docker Desktop Installer.exe"
```

The script selects the WSL 2 Linux backend, installs the application at
`D:\\DockerDesktop\\app`, stores WSL images/volumes/cache at `D:\\DockerDesktop\\wsl`,
and disables Windows containers.

Run the isolated checks after Docker Desktop is running:

```powershell
.\\scripts\\checks.ps1
# equivalent: docker compose run --rm checks
```

Use the development shell only for source work:

```powershell
docker compose up -d dev
docker compose exec dev bash
docker compose down
```

The image copies only source and test files listed in `Dockerfile.dev`; rebuild it
after host-side edits with `docker compose build`. It deliberately has no bind mount,
so a local `.env` or credential store is never available inside a container.

## Portable EXE

The final artifact is an unsigned, single-file Windows executable. Build it on the
Windows host (not in Docker):

```powershell
.\\scripts\\build_exe.ps1
```

It creates `dist\\WeChatAutoReplyLab.exe` and
`dist\\WeChatAutoReplyLab.exe.sha256`. No installer or code signing is generated.
Review [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing it;
in particular, the installed `wxauto4` package does not declare a license.

## Verification

```powershell
pytest
ruff check .
ruff format --check .
```

Manual acceptance sequence: verify the GUI simulation loop, run the dedicated WeChat
test account in dry-run mode, verify audit results are `dry_run` and send nothing,
verify pause/tray/exit behavior, and only then decide whether to enable live sending.
