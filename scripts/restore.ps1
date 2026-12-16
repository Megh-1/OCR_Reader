<#
.SYNOPSIS
Restores a backup made by scripts/backup.ps1 or scripts/backup.sh into the pilot stack, replacing the current database.
The Windows twin of scripts/restore.sh, step for step.

.DESCRIPTION
In order: checks every file against the MANIFEST; stops the API, workers and UI (nothing writes during the restore); drops and
recreates the database and loads the dump; puts documents that were mid-read at backup time back to "queued" (their jobs were in
Redis, which is not restored), so the API re-queues them on start; optionally restores the certificates and the reader profiles;
starts the API, which migrates the database up if the backup is older than the code, then the rest. The current database is gone
afterwards: take a backup first if it may be needed.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\restore.ps1 backups\awb-pilot-20261216T120000Z -WithCertificates -WithProfiles
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Backup,
    [switch]$WithCertificates,
    [switch]$WithProfiles,
    [switch]$Yes
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ComposeFile = if ($env:COMPOSE_FILE) { $env:COMPOSE_FILE } else { "deploy/docker-compose.prod.yml" }
$EnvFile = if ($env:ENV_FILE) { $env:ENV_FILE } else { "deploy/pilot.env" }

function Invoke-Compose {
    # Binary files go in with "compose cp", never through a PowerShell pipe (5.1 would re-encode them as text).
    & docker compose -f $ComposeFile --env-file $EnvFile @args
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($args -join ' ') failed (exit $LASTEXITCODE)" }
}

function Get-ProfileDir {
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^READER_PROFILE_DIR=' } | Select-Object -Last 1
    $dir = if ($line) { ($line -replace '^READER_PROFILE_DIR=', '').Trim() } else { "" }
    if (-not $dir) { $dir = "../data/reader_profiles" }
    if ([IO.Path]::IsPathRooted($dir)) { return $dir }
    return Join-Path (Split-Path $ComposeFile -Parent) $dir
}

$src = $Backup.TrimEnd('\', '/')
$manifest = Join-Path $src "MANIFEST"
$dump = Join-Path $src "idp_pipeline.dump"
if (-not ((Test-Path -LiteralPath $manifest) -and (Test-Path -LiteralPath $dump))) { throw "$src is not a backup (no MANIFEST or dump)" }

Write-Host "checking $src"
$lines = Get-Content -LiteralPath $manifest
$start = [Array]::IndexOf($lines, "sha256:")
if ($start -lt 0) { throw "MANIFEST has no sha256 section" }
foreach ($entry in $lines[($start + 1)..($lines.Count - 1)]) {
    if (-not $entry.Trim()) { continue }
    $hash, $name = $entry -split '\s+', 2
    $name = $name.Trim().TrimStart('*')  # sha256sum marks binary-mode lines "hash *name" (backup.sh on some systems)
    $file = Join-Path $src $name
    if (-not (Test-Path -LiteralPath $file)) { throw "missing $name" }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -ne $hash.ToUpperInvariant()) { throw "checksum mismatch: $name" }
}
$lines | Where-Object { $_ -match '^(created_utc|git_commit|alembic_revision):' } | ForEach-Object { Write-Host $_ }

if (-not $Yes) {
    $answer = Read-Host "This REPLACES the database of the running stack with this backup. Type 'restore' to go on"
    if ($answer -ne "restore") { Write-Host "cancelled"; exit 1 }
}

Write-Host "stopping the API, the workers and the UI"
Invoke-Compose stop worker app frontend

Write-Host "loading the database"
Invoke-Compose cp $dump postgres:/tmp/idp_pipeline.dump
Invoke-Compose exec -T postgres psql -U idp -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS idp_pipeline WITH (FORCE)" -c "CREATE DATABASE idp_pipeline OWNER idp"
Invoke-Compose exec -T postgres pg_restore -U idp -d idp_pipeline --no-owner --exit-on-error /tmp/idp_pipeline.dump
Invoke-Compose exec -T postgres rm -f /tmp/idp_pipeline.dump
# A document being read (or waiting for a retry) had its job in Redis, which a restore does not bring back. Its upload is still
# in the row while it is unfinished, so "queued" makes the API's start-up sweep (batch.requeue_stranded) queue it again.
$requeue = "WITH r AS (UPDATE batch_documents SET status = 'queued' WHERE status IN ('processing', 'retrying') AND payload IS NOT NULL RETURNING 1) SELECT count(*) FROM r"
$requeued = (Invoke-Compose exec -T postgres psql -U idp -d idp_pipeline -v ON_ERROR_STOP=1 -tAc $requeue | Out-String).Trim()
Write-Host "$requeued unfinished document(s) will be queued again"

$certs = Join-Path $src "caddy_data.tar.gz"
if ($WithCertificates -and (Test-Path -LiteralPath $certs)) {
    Write-Host "restoring certificates"
    Invoke-Compose cp $certs proxy:/tmp/caddy_data.tar.gz
    Invoke-Compose exec -T proxy sh -c "find /data -mindepth 1 -delete && tar -C /data -xzf /tmp/caddy_data.tar.gz && rm -f /tmp/caddy_data.tar.gz"
    Invoke-Compose restart proxy
}

$profileArchive = Join-Path $src "reader_profiles.tar.gz"
if ($WithProfiles -and (Test-Path -LiteralPath $profileArchive)) {
    $profiles = Get-ProfileDir
    Write-Host "restoring reader profiles into $profiles (files there with the same name are overwritten)"
    New-Item -ItemType Directory -Force -Path $profiles | Out-Null
    & "$env:SystemRoot\System32\tar.exe" -C $profiles -xzf $profileArchive  # not a GNU tar from PATH: it reads "C:" as a host
    if ($LASTEXITCODE -ne 0) { throw "untar into $profiles failed" }
}

Write-Host "starting (the API migrates the database first)"
Invoke-Compose up -d --wait app
Invoke-Compose up -d --wait worker frontend proxy
$revision = (Invoke-Compose exec -T postgres psql -U idp -d idp_pipeline -tAc "SELECT version_num FROM alembic_version" | Out-String).Trim()
Write-Host "restored from $src; revision now: $revision"
