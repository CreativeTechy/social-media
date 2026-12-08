#!/usr/bin/env bash
# One-time move of the compose stack's database from PostgreSQL 16 to 18.
#
# PG 18 can't open a 16 data directory, and the 18 image also moved its data
# path, so compose.yaml now points `db` at a new `pgdata18` volume. This
# script fills that volume from the old `pgdata` one: dump 16 -> initialize 18
# -> restore -> compare per-table row counts. The old volume is only read,
# never modified, so rolling back is just reverting compose.yaml.
#
# Run from anywhere (Git Bash on Windows is fine):  bash scripts/upgrade-postgres-18.sh
# It stops `backend` and `db` first and leaves them stopped, including when it
# fails (nothing is lost then: the old volume is never modified). Start the
# stack again afterwards with `podman compose up -d`.
#
# Runs against Podman by default (Docker if podman isn't installed); set
# CONTAINER_ENGINE=docker to migrate a Docker host's volumes instead - the two
# engines keep separate volume stores.
#
# Not needed on a fresh install (no old volume): the 18 container initializes
# itself from backend/schema.sql like before.
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash: don't rewrite /var/lib/... container paths

cd "$(dirname "$0")/.."
ENGINE=${CONTAINER_ENGINE:-$(command -v podman >/dev/null 2>&1 && echo podman || echo docker)}
# Every call below goes to the chosen engine; podman takes the same arguments.
docker() { command "$ENGINE" "$@"; }
ENV_FILE=backend/.env
OLD_IMAGE=docker.io/library/postgres:16
NEW_IMAGE=$(docker compose config --images | grep -m1 -E '(^|/)postgres:')
PROJECT=${COMPOSE_PROJECT_NAME:-$(docker compose config --format json | sed -n 's/^ *"name": *"\([^"]*\)".*/\1/p' | head -1)}
[ -n "$PROJECT" ] || { echo "error: could not determine the compose project name; set COMPOSE_PROJECT_NAME" >&2; exit 1; }
OLD_VOL="${PROJECT}_pgdata"
NEW_VOL="${PROJECT}_pgdata18"
SRC=pg-upgrade-src
DST=pg-upgrade-dst
BACKUP_DIR=backups
DUMP="$BACKUP_DIR/${PROJECT}-pg16-$(date +%Y%m%d-%H%M%S).dump"

# Same keys the compose `db` service reads; quotes and CRLF tolerated.
env_value() {
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$ENV_FILE" | tail -1 | tr -d '\r' |
    sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
PG_USER=$(env_value POSTGRES_USER); PG_USER=${PG_USER:-postgres}
PG_DB=$(env_value POSTGRES_DB); PG_DB=${PG_DB:-$PG_USER}
PG_PASSWORD=$(env_value POSTGRES_PASSWORD)

log() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

CREATED_NEW_VOL=0
STOPPED_APP=0
cleanup() {
  local status=$?
  docker rm -f "$SRC" "$DST" >/dev/null 2>&1 || true
  if [ "$status" -ne 0 ]; then
    # $NEW_VOL was verified absent at start, so a half-built one is ours to drop.
    [ "$CREATED_NEW_VOL" = 1 ] && docker volume rm "$NEW_VOL" >/dev/null 2>&1 || true
    [ "$STOPPED_APP" = 1 ] && printf 'The backend and db are still stopped. %s was not modified; fix the error above and re-run, or revert compose.yaml and `$ENGINE compose up -d`.
' "$OLD_VOL" >&2
  fi
}
trap cleanup EXIT

# Exact per-table row counts, one "table|count" line each, for the before/after diff.
COUNT_SQL="select table_name || '|' || (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text
from information_schema.tables where table_schema = 'public' and table_type = 'BASE TABLE' order by table_name"

row_counts() { docker exec "$1" psql -U "$PG_USER" -d "$PG_DB" -At -v ON_ERROR_STOP=1 -c "$COUNT_SQL"; }

wait_ready() {
  local container=$1 i logs
  for i in $(seq 1 90); do
    # A fresh data dir first runs a temporary socket-only server for initdb
    # scripts; only trust pg_isready once that phase has finished.
    # Captured first: `docker logs | grep -q` under pipefail can fail on SIGPIPE.
    if [ "$2" = fresh ]; then
      logs=$(docker logs "$container" 2>&1 || true)
      case "$logs" in *'PostgreSQL init process complete'*) ;; *) sleep 1; continue ;; esac
    fi
    docker exec "$container" pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1 && return 0
    sleep 1
  done
  docker logs --tail 50 "$container" >&2
  die "$container did not become ready"
}

[ -f "$ENV_FILE" ] || die "$ENV_FILE not found"
[ -n "$NEW_IMAGE" ] || die "no postgres image found in compose.yaml"
case "$NEW_IMAGE" in postgres:18*|*/postgres:18*) ;; *) die "compose.yaml db image is $NEW_IMAGE, expected postgres:18.x" ;; esac

if ! docker volume inspect "$OLD_VOL" >/dev/null 2>&1; then
  log "No $OLD_VOL volume - nothing to migrate. '$ENGINE compose up -d' initializes $NEW_VOL from schema.sql."
  exit 0
fi
if docker volume inspect "$NEW_VOL" >/dev/null 2>&1; then
  die "$NEW_VOL already exists. If it is a failed earlier attempt, remove it with '$ENGINE volume rm $NEW_VOL' and re-run."
fi

log "Stopping backend and db"
docker compose stop backend db >/dev/null
STOPPED_APP=1

log "Starting $OLD_IMAGE on $OLD_VOL (read side)"
docker run -d --name "$SRC" -v "$OLD_VOL":/var/lib/postgresql/data "$OLD_IMAGE" >/dev/null
wait_ready "$SRC" existing
docker exec "$SRC" psql -U "$PG_USER" -d "$PG_DB" -Atc 'select version()'

log "Dumping $PG_DB to $DUMP"
mkdir -p "$BACKUP_DIR"
docker exec "$SRC" pg_dump -U "$PG_USER" -d "$PG_DB" -Fc -f /tmp/db.dump
docker cp "$SRC":/tmp/db.dump "$DUMP"
BEFORE=$(row_counts "$SRC")
docker rm -f "$SRC" >/dev/null

# No schema.sql mount here: the restore brings the schema (and every migration
# applied since) along with the data, so the target database must start empty.
log "Initializing $NEW_IMAGE on $NEW_VOL"
docker volume create "$NEW_VOL" >/dev/null
CREATED_NEW_VOL=1
docker run -d --name "$DST" -v "$NEW_VOL":/var/lib/postgresql \
  -e POSTGRES_USER="$PG_USER" -e POSTGRES_DB="$PG_DB" -e POSTGRES_PASSWORD="$PG_PASSWORD" \
  "$NEW_IMAGE" >/dev/null
wait_ready "$DST" fresh

log "Restoring"
docker cp "$DUMP" "$DST":/tmp/db.dump
docker exec "$DST" pg_restore -U "$PG_USER" -d "$PG_DB" --no-owner --single-transaction --exit-on-error /tmp/db.dump
docker exec "$DST" vacuumdb -U "$PG_USER" -d "$PG_DB" --analyze-only --quiet
AFTER=$(row_counts "$DST")
docker rm -f "$DST" >/dev/null

if [ "$BEFORE" != "$AFTER" ]; then
  diff <(printf '%s\n' "$BEFORE") <(printf '%s\n' "$AFTER") >&2 || true
  die "row counts differ between 16 and 18 (diff above). $OLD_VOL is untouched; remove $NEW_VOL and investigate."
fi

log "Done: $(printf '%s\n' "$AFTER" | wc -l | tr -d ' ') tables, row counts match."
cat <<EOF

Next:
  $ENGINE compose up -d            # db now runs $NEW_IMAGE on $NEW_VOL
Rollback (until you delete it): revert compose.yaml - $OLD_VOL was not modified.
Once satisfied:
  $ENGINE volume rm $OLD_VOL
  rm $DUMP
EOF
