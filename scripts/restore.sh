#!/usr/bin/env bash
# Restores a backup made by scripts/backup.sh into the pilot stack, replacing the current database.
#
#   scripts/restore.sh backups/awb-pilot-20261216T120000Z [--with-certificates] [--with-profiles] [--yes]
#
# What it does, in order: checks every file against the MANIFEST; stops the API and workers (nothing writes during the
# restore); drops and recreates the database and loads the dump; puts documents that were mid-read when the backup was taken
# back to "queued" (their jobs were in Redis, which is not restored), so the API re-queues them on start; optionally restores the
# certificates and the reader profiles; starts the API, which migrates the database up if the backup is older than the code,
# and then the workers. The current database is gone afterwards: take a backup first if it may be needed.
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows would otherwise rewrite container paths such as /data; no effect elsewhere

usage() { echo "usage: $0 BACKUP_DIR [--with-certificates] [--with-profiles] [--yes]" >&2; exit 2; }
[ $# -ge 1 ] || usage
SRC="${1%/}"; shift
CERTS=0; PROFILES=0; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --with-certificates) CERTS=1 ;;
    --with-profiles) PROFILES=1 ;;
    --yes) YES=1 ;;
    *) usage ;;
  esac
  shift
done

COMPOSE_FILE="${COMPOSE_FILE:-deploy/docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-deploy/pilot.env}"
# The host directory bind-mounted as /app/reader_profiles: READER_PROFILE_DIR from the env file; compose reads a relative path
# against the compose file's directory.
profile_dir() {
  local dir
  dir="$(sed -n 's/^READER_PROFILE_DIR=//p' "$ENV_FILE" | tail -n 1 | tr -d '\r')"
  dir="${dir:-../data/reader_profiles}"
  case "$dir" in /* | [A-Za-z]:*) echo "$dir" ;; *) echo "$(dirname "$COMPOSE_FILE")/$dir" ;; esac
}
compose() { docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" "$@"; }
psql_admin() { compose exec -T postgres psql -U idp -d postgres -v ON_ERROR_STOP=1 "$@"; }

[ -f "$SRC/MANIFEST" ] && [ -f "$SRC/idp_pipeline.dump" ] || { echo "error: $SRC is not a backup (no MANIFEST or dump)" >&2; exit 1; }
echo "checking $SRC"
(cd "$SRC" && sed -n '/^sha256:$/,$p' MANIFEST | tail -n +2 | sha256sum --check --quiet) || { echo "error: checksum mismatch" >&2; exit 1; }
grep -E '^(created_utc|git_commit|alembic_revision):' "$SRC/MANIFEST"

if [ "$YES" -ne 1 ]; then
  read -r -p "This REPLACES the database of the running stack with this backup. Type 'restore' to go on: " answer
  [ "$answer" = "restore" ] || { echo "cancelled"; exit 1; }
fi

echo "stopping the API, the workers and the UI"
compose stop worker app frontend

echo "loading the database"
psql_admin -c "DROP DATABASE IF EXISTS idp_pipeline WITH (FORCE)" -c "CREATE DATABASE idp_pipeline OWNER idp"
compose exec -T postgres pg_restore -U idp -d idp_pipeline --no-owner --exit-on-error < "$SRC/idp_pipeline.dump"
# A document that was being read (or waiting for a retry) had its job in Redis, which a restore does not bring back. Its upload is
# still in the row while it is unfinished, so "queued" makes the API's start-up sweep (batch.requeue_stranded) queue it again.
requeued="$(compose exec -T postgres psql -U idp -d idp_pipeline -v ON_ERROR_STOP=1 -tAc \
  "WITH r AS (UPDATE batch_documents SET status = 'queued' WHERE status IN ('processing', 'retrying') AND payload IS NOT NULL RETURNING 1)
   SELECT count(*) FROM r" | tr -d '\r')"
echo "$requeued unfinished document(s) will be queued again"

if [ "$CERTS" -eq 1 ] && [ -f "$SRC/caddy_data.tar.gz" ]; then
  echo "restoring certificates"
  compose exec -T proxy sh -c 'find /data -mindepth 1 -delete && tar -C /data -xzf -' < "$SRC/caddy_data.tar.gz"
  compose restart proxy
fi

if [ "$PROFILES" -eq 1 ] && [ -f "$SRC/reader_profiles.tar.gz" ]; then
  profiles="$(profile_dir)"
  echo "restoring reader profiles into $profiles (files there with the same name are overwritten)"
  mkdir -p "$profiles" && tar -C "$profiles" -xzf - < "$SRC/reader_profiles.tar.gz"
fi

echo "starting (the API migrates the database first)"
compose up -d --wait app
compose up -d --wait worker frontend proxy
echo "restored from $SRC; revision now: $(compose exec -T postgres psql -U idp -d idp_pipeline -tAc 'SELECT version_num FROM alembic_version')"
