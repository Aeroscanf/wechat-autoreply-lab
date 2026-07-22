param(
    [Parameter(Mandatory)]
    [string]$InstallerPath
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    throw "Docker Desktop installer was not found: $InstallerPath"
}

$arguments = @(
    "install",
    "--backend=wsl-2",
    "--installation-dir=D:\DockerDesktop\app",
    "--wsl-default-data-root=D:\DockerDesktop\wsl",
    "--no-windows-containers"
)
$installer = Start-Process `
    -FilePath $InstallerPath `
    -ArgumentList $arguments `
    -Wait `
    -PassThru `
    -Verb RunAs
if ($installer.ExitCode -ne 0) {
    throw "Docker Desktop installer failed with exit code $($installer.ExitCode)."
}
