#!/usr/bin/env bash
# ReleaseGuard restore test (SCRUM-97): load a backup dump into a throwaway Postgres container,
# check the schema with the backend image's `alembic current`, and print row counts.
#
#   restore.sh [--env-file F] [--compose-file F] [--backend-image IMG] <dump>
#
# Touches nothing but its own scratch container, its data volume and an internal network (no
# route out), all removed on exit. The scratch database gets a random password, kept only in a
# mode-600 temp file. Non-zero on any failure.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
env_file="$repo_root/.env"
compose_file="$repo_root/infra/docker-compose.prod.yml"
backend_image=""
dump=""

while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) env_file="${2:?--env-file needs a value}"; shift 2 ;;
    --compose-file) compose_file="${2:?--compose-file needs a value}"; shift 2 ;;
    --backend-image) backend_image="${2:?--backend-image needs a value}"; shift 2 ;;
    -*) echo "restore: unknown argument: $1" >&2; exit 2 ;;
    *) dump="$1"; shift ;;
  esac
done

die() { echo "restore: FAILED: $1" >&2; exit 1; }

[ -n "$dump" ] || die "usage: restore.sh [options] <dump>"
[ -f "$dump" ] || die "dump file not found"
[ -s "$dump" ] || die "dump file is empty"
if [ -z "$backend_image" ]; then
  [ -f "$env_file" ] || die "env file not found (pass --env-file or --backend-image)"
fi

suffix="$$-$(date +%s)"
scratch="rg-restore-db-$suffix"
net="rg-restore-net-$suffix"

umask 077
tmp_dir="$(mktemp -d)"

cleanup() {
  # -v also removes the anonymous data volume, which holds the restored (production) rows.
  docker rm -f -v "$scratch" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

# Passwords travel in mode-600 env files, never on a command line (`ps` would show them).
password="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=releaseguard\n' "$password" > "$tmp_dir/db.env"
# `alembic current` needs only these; no production value (App key, webhook secret, encryption
# key, AI key) goes into the container that reads the restored data.
printf 'DATABASE_URL=postgresql+psycopg://postgres:%s@%s:5432/releaseguard\nENV=production\nSITE_ORIGIN=https://restore.invalid\n' \
  "$password" "$scratch" > "$tmp_dir/app.env"

if [ -z "$backend_image" ]; then
  cid="$(docker compose --env-file "$env_file" -f "$compose_file" ps -q backend 2>/dev/null | head -n 1)" || true
  [ -n "$cid" ] || die "no running backend found; pass --backend-image"
  backend_image="$(docker inspect -f '{{.Config.Image}}' "$cid")" || die "cannot inspect the backend container"
fi

# --internal: neither container needs a route out, so a crafted dump can't reach anything.
docker network create --internal "$net" >/dev/null || die "cannot create the scratch network"
# No published port; network clients need the password, `docker exec` uses the local socket.
docker run -d --name "$scratch" --network "$net" --env-file "$tmp_dir/db.env" \
  postgres:17-alpine >/dev/null || die "cannot start the scratch database"

ready=0
# Over TCP, never the socket: on first start the image runs a temporary init server that answers
# on the socket only, then stops, so a socket check could pass just before pg_restore fails.
for _ in $(seq 1 60); do
  if docker exec "$scratch" pg_isready -h 127.0.0.1 -U postgres -d releaseguard >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[ "$ready" -eq 1 ] || die "scratch database did not become ready"

docker exec -i "$scratch" pg_restore -U postgres -d releaseguard --no-owner --no-privileges --exit-on-error < "$dump" \
  || die "pg_restore failed"
echo "restore: pg_restore ok"

# The env file (only the settings above) points DATABASE_URL at the scratch database.
docker run --rm --network "$net" --env-file "$tmp_dir/app.env" \
  "$backend_image" alembic current 2>&1 | grep -E '^[0-9a-f]+' \
  || die "alembic current reported no revision"

for t in workspaces users deployments audit_logs; do
  n="$(docker exec "$scratch" psql -U postgres -d releaseguard -tAc "select count(*) from $t")" \
    || die "cannot count $t"
  echo "restore: $t=$n"
done
echo "restore: ok"
