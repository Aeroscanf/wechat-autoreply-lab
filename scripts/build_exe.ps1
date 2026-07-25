param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

& $Python -c "import PyInstaller, PySide6, comtypes, win32api; from wechat_autoreply.adapters.windows_wechat import _prepare_comtypes_generation_cache; _prepare_comtypes_generation_cache(); import wxauto4"
if ($LASTEXITCODE -ne 0) {
    & $Python -m pip install -e ".[desktop,windows,build]"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install the desktop build dependencies."
    }
}

& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "WeChatAutoReplyLab" `
    --paths "src" `
    --collect-all "PySide6" `
    --collect-all "wxauto4" `
    --collect-all "comtypes" `
    --collect-all "win32com" `
    --hidden-import "comtypes.client" `
    --hidden-import "pythoncom" `
    --hidden-import "pywintypes" `
    --hidden-import "win32api" `
    --add-data "THIRD_PARTY_NOTICES.md;." `
    "src\wechat_autoreply\desktop_entry.py"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller did not complete successfully."
}

$executable = Join-Path $projectRoot "dist\WeChatAutoReplyLab.exe"
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Expected executable was not created: $executable"
}
$hash = Get-FileHash -LiteralPath $executable -Algorithm SHA256
"$($hash.Hash)  WeChatAutoReplyLab.exe" | Set-Content -LiteralPath "$executable.sha256" -Encoding ASCII
Copy-Item -LiteralPath (Join-Path $projectRoot "THIRD_PARTY_NOTICES.md") `
    -Destination (Join-Path $projectRoot "dist\THIRD_PARTY_NOTICES.md") `
    -Force
Write-Host "Built $executable"
