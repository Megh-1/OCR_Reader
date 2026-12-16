<#
.SYNOPSIS
Backs up the pilot stack (deploy/docker-compose.prod.yml) while it runs. The Windows twin of scripts/backup.sh: same files,
same MANIFEST, so either restore script reads a backup made by either backup script.

.DESCRIPTION
  idp_pipeline.dump        the whole database (pg_dump custom format), uploads included: there is no other upload storage
  caddy_data.tar.gz        certificates, and with TLS_MODE=internal the root key the clients trust
  reader_profiles.tar.gz   the bind-mounted reader profiles (only if the directory exists)
  MANIFEST                 when, from which commit, the migration revision, and a sha256 per file

The backup holds personal data and password hashes: -Out must be on encrypted storage readable by the operator only, and a
copy must leave the host.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\backup.ps1 -Out D:\awb-backups -Keep 14
#>
[CmdletBinding()]
param(
    [string]$Out = "backups",
    [ValidateRange(0, [int]::MaxValue)][int]$Keep = 0
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ComposeFile = if ($env:COMPOSE_FILE) { $env:COMPOSE_FILE } else { "deploy/docker-compose.prod.yml" }
$EnvFile = if ($env:ENV_FILE) { $env:ENV_FILE } else { "deploy/pilot.env" }

function Invoke-Compose {
    # Never pipe binary through PowerShell: Windows PowerShell 5.1 re-encodes redirected output as text and corrupts it.
    # Every binary file is written inside a container and copied out with "compose cp".
    & docker compose -f $ComposeFile --env-file $EnvFile @args
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($args -join ' ') failed (exit $LASTEXITCODE)" }
}

function Get-ProfileDir {
    # READER_PROFILE_DIR from the env file; compose reads a relative path against the compose file's directory.
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^READER_PROFILE_DIR=' } | Select-Object -Last 1
    $dir = if ($line) { ($line -replace '^READER_PROFILE_DIR=', '').Trim() } else { "" }
    if (-not $dir) { $dir = "../data/reader_profiles" }
    if ([IO.Path]::IsPathRooted($dir)) { return $dir }
    return Join-Path (Split-Path $ComposeFile -Parent) $dir
}

function Write-Lf([string]$Path, [string[]]$Lines) {
    # LF and no BOM, so restore.sh's sha256sum --check reads the MANIFEST as well.
    # .NET resolves relative paths against the process directory, not PowerShell's location: hand it a full path.
    $full = Join-Path (Resolve-Path -LiteralPath (Split-Path $Path -Parent)).Path (Split-Path $Path -Leaf)
    [IO.File]::WriteAllText($full, (($Lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
}

$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$dest = Join-Path $Out "awb-pilot-$stamp"
New-Item -ItemType Directory -Force -Path $dest | Out-Null

Write-Host "database -> $dest\idp_pipeline.dump"
Invoke-Compose exec -T postgres pg_dump -U idp -d idp_pipeline -Fc --no-owner -f /tmp/idp_pipeline.dump
# A dump that pg_restore cannot list is not a backup.
Invoke-Compose exec -T postgres pg_restore --list /tmp/idp_pipeline.dump | Out-Null
Invoke-Compose cp postgres:/tmp/idp_pipeline.dump "$dest/idp_pipeline.dump"
Invoke-Compose exec -T postgres rm -f /tmp/idp_pipeline.dump

Write-Host "certificates -> $dest\caddy_data.tar.gz"
Invoke-Compose exec -T proxy tar -C /data -czf /tmp/caddy_data.tar.gz .
Invoke-Compose cp proxy:/tmp/caddy_data.tar.gz "$dest/caddy_data.tar.gz"
Invoke-Compose exec -T proxy rm -f /tmp/caddy_data.tar.gz

$profiles = Get-ProfileDir
if (Test-Path -LiteralPath $profiles -PathType Container) {
    Write-Host "reader profiles -> $dest\reader_profiles.tar.gz"
    # Windows' own bsdtar by full path: a GNU tar earlier on PATH (Git for Windows) reads "C:" as a remote host.
    & "$env:SystemRoot\System32\tar.exe" -C $profiles -czf "$dest/reader_profiles.tar.gz" .
    if ($LASTEXITCODE -ne 0) { throw "tar of $profiles failed" }
}

$revision = (Invoke-Compose exec -T postgres psql -U idp -d idp_pipeline -tAc "SELECT version_num FROM alembic_version" | Out-String).Trim()
$commit = (& git rev-parse HEAD 2>$null | Out-String).Trim()
if (-not $commit) { $commit = "unknown" }
$sums = Get-ChildItem -LiteralPath $dest -File | Where-Object { $_.Name -like "*.dump" -or $_.Name -like "*.tar.gz" } | Sort-Object Name |
    ForEach-Object { "{0}  {1}" -f (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant(), $_.Name }
Write-Lf (Join-Path $dest "MANIFEST") (@("created_utc: $stamp", "git_commit: $commit", "alembic_revision: $revision", "sha256:") + $sums)
$size = (Get-ChildItem -LiteralPath $dest -File | Measure-Object Length -Sum).Sum
Write-Host ("done: {0} ({1:N1} MB)" -f $dest, ($size / 1MB))

if ($Keep -gt 0) {
    # Newest first by name (the names are UTC timestamps); only awb-pilot-* directories are ever touched.
    Get-ChildItem -LiteralPath $Out -Directory -Filter "awb-pilot-*" | Sort-Object Name -Descending | Select-Object -Skip $Keep |
        ForEach-Object { Write-Host "removing old backup $($_.FullName)"; Remove-Item -LiteralPath $_.FullName -Recurse }
}
