# Build a slim upload archive for a Tencent Cloud Lighthouse instance.
# Usage:
#   powershell -ExecutionPolicy Bypass -File deploy/package.ps1
#   powershell -ExecutionPolicy Bypass -File deploy/package.ps1 -OutFile D:\tmp\bclens-deploy.tar.gz
param(
    [string]$OutFile = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutFile) { $OutFile = Join-Path $root "bclens-deploy.tar.gz" }

$items = @(
    "Dockerfile",
    ".dockerignore",
    "requirements.txt",
    "docker-compose.yml",
    "bclens_web",
    "bclens/bclens"
)

$excludes = @(
    "--exclude=bclens_web/__pycache__",
    "--exclude=bclens_web/data/cnmeme_sync",
    "--exclude=bclens/bclens/ml",
    "--exclude=bclens/bclens/nlp/data/_backup",
    "--exclude=*/__pycache__/*",
    "--exclude=*.pyc"
)

if (Test-Path $OutFile) { Remove-Item $OutFile -Force }

$tarArgs = @("-czf", $OutFile, "-C", $root) + $excludes + $items
& tar @tarArgs
if ($LASTEXITCODE -ne 0) { throw "tar failed with exit code $LASTEXITCODE" }

$sizeMb = [math]::Round((Get-Item $OutFile).Length / 1MB, 1)
Write-Output "created $OutFile ($sizeMb MB)"
