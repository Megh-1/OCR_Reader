#!/usr/bin/env bash
# Backs up the pilot stack (deploy/docker-compose.prod.yml) while it runs:
#   idp_pipeline.dump   the whole database, pg_dump custom format: results, review state, audit trail, users, API keys,
#                       templates AND the uploads (originals wait in batch_documents.payload; page images are in
#                       extraction_results). There is no other upload storage.
#   caddy_data.tar.gz   certificates, and with TLS_MODE=internal the root key clients were told to trust
#   reader_profiles.tar.gz   the bind-mounted reader profiles (only if the directory exists)
#   MANIFEST            when, from which commit, the database's migration revision, and a sha256 per file
#
#   scripts/backup.sh [--out DIR] [--keep N]      (from the repository root; default DIR=backups)
#
# --keep N deletes all but the newest N backups in DIR afterwards (only directories this script named). The backup holds
# personal data and password hashes: DIR must be on encrypted storage readable by the operator only, and a copy must leave the host.
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows would otherwise rewrite container paths such as /data; no effect elsewhere

OUT=backups
KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;
    --keep) KEEP="$2"; shift 2 ;;
    *) echo "usage: $0 [--out DIR] [--keep N]" >&2; exit 2 ;;
  esac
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

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dest="$OUT/awb-pilot-$stamp"
mkdir -p "$dest"
umask 077

echo "database -> $dest/idp_pipeline.dump"
compose exec -T postgres pg_dump -U idp -d idp_pipeline -Fc --no-owner > "$dest/idp_pipeline.dump"
# A dump that pg_restore cannot list is not a backup.
compose exec -T postgres pg_restore --list < "$dest/idp_pipeline.dump" > /dev/null

echo "certificates -> $dest/caddy_data.tar.gz"
compose exec -T proxy tar -C /data -czf - . > "$dest/caddy_data.tar.gz"

profiles="$(profile_dir)"
if [ -n "$profiles" ] && [ -d "$profiles" ]; then
  echo "reader profiles -> $dest/reader_profiles.tar.gz"
  tar -C "$profiles" -czf - . > "$dest/reader_profiles.tar.gz" # through stdout: GNU tar reads "C:/..." in -f as a remote host
fi

revision="$(compose exec -T postgres psql -U idp -d idp_pipeline -tAc 'SELECT version_num FROM alembic_version')"
{
  echo "created_utc: $stamp"
  echo "git_commit: $(git rev-parse HEAD 2>/dev/null || echo unknown)"
  echo "alembic_revision: $revision"
  echo "sha256:"
  (cd "$dest" && sha256sum -- *.dump *.tar.gz)
} > "$dest/MANIFEST"
echo "done: $dest ($(du -sh "$dest" | cut -f1))"

if [ "$KEEP" -gt 0 ]; then
  # Newest first by name (the names are UTC timestamps); only awb-pilot-* directories are ever touched.
  ls -1d "$OUT"/awb-pilot-*/ 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do
    echo "removing old backup $old"
    rm -r -- "$old"
  done
fi
