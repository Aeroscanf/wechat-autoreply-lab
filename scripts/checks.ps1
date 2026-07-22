param()

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

$dockerCommand = Get-Command docker -ErrorAction SilentlyContinue
if ($null -eq $dockerCommand) {
    $dockerPath = "D:\DockerDesktop\app\resources\bin\docker.exe"
    if (-not (Test-Path -LiteralPath $dockerPath -PathType Leaf)) {
        throw "Docker CLI was not found. Start Docker Desktop or open a new PowerShell session."
    }
} else {
    $dockerPath = $dockerCommand.Path
}

& $dockerPath compose run --build --rm checks
