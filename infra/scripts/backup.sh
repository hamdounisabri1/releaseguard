#!/usr/bin/env bash
# ReleaseGuard backup (SCRUM-97): pg_dump of the compose `db` service, retention, off-host copy.
#
#   backup.sh [--env-file F] [--compose-file F] [--dest DIR] [--local-only]
#
# Writes <dest>/daily/rg-<UTC stamp>.dump (Sundays also <dest>/weekly/), keeps the 7 newest
# daily and 4 newest weekly dumps, then copies the new dump to $BACKUP_OFFHOST_DEST
# (rsync or scp target, e.g. user@host:/path/). Without that variable the run fails unless
# --local-only is given. Every failure: non-zero exit, one line on stderr and in <dest>/backup.log.
# The copy never prompts and never trusts an unknown host key (BatchMode, StrictHostKeyChecking=yes):
# put the backup host's key in known_hosts first. Dumps are mode 600; no secret is ever printed (the database password stays inside the container).
set -euo pipefail
umask 077

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
env_file="$repo_root/.env"
compose_file="$repo_root/infra/docker-compose.prod.yml"
dest=""
local_only=0

while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) env_file="${2:?--env-file needs a value}"; shift 2 ;;
    --compose-file) compose_file="${2:?--compose-file needs a value}"; shift 2 ;;
    --dest) dest="${2:?--dest needs a value}"; shift 2 ;;
    --local-only) local_only=1; shift ;;
    *) echo "backup: unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$dest" ]; then
  if [ "$(id -u)" = "0" ]; then dest=/var/backups/releaseguard; else dest="$HOME/backups/releaseguard"; fi
fi

mkdir -p "$dest/daily" "$dest/weekly"
log_file="$dest/backup.log"

log() {
  local line
  line="$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: $*"
  echo "$line" >> "$log_file"
  echo "$line" >&2
}

tmp=""
fail() {
  log "FAILED: $1"
  [ -n "$tmp" ] && rm -f "$tmp"
  exit 1
}

if [ "$local_only" -eq 0 ] && [ -z "${BACKUP_OFFHOST_DEST:-}" ]; then
  fail "BACKUP_OFFHOST_DEST is not set (set it, or pass --local-only)"
fi

# A run killed mid-dump (SIGKILL, OOM, reboot) leaves a .partial that `fail` never saw.
rm -f "$dest"/daily/*.partial

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
daily="$dest/daily/rg-$stamp.dump"
tmp="$daily.partial"

docker compose --env-file "$env_file" -f "$compose_file" exec -T db \
  sh -c 'pg_dump -Fc -U "$POSTGRES_USER" releaseguard' > "$tmp" 2>/dev/null \
  || fail "pg_dump failed"
[ -s "$tmp" ] || fail "pg_dump produced an empty file"
chmod 600 "$tmp"
mv "$tmp" "$daily"
tmp=""

# BACKUP_DOW is a test hook; 7 = Sunday.
if [ "${BACKUP_DOW:-$(date -u +%u)}" = "7" ]; then
  cp "$daily" "$dest/weekly/rg-$stamp.dump"
  chmod 600 "$dest/weekly/rg-$stamp.dump"
fi

prune() { # dir keep: only finished dumps count (a killed run's .partial is never kept as one)
  local f
  # shellcheck disable=SC2012
  { ls -1 "$1" 2>/dev/null | grep -E '^rg-[0-9]{8}T[0-9]{6}Z\.dump$' || true; } | sort -r | tail -n +"$(($2 + 1))" | while read -r f; do
    rm -f "$1/$f"
  done
}
prune "$dest/daily" 7
prune "$dest/weekly" 4

if [ "$local_only" -eq 0 ]; then
  if command -v rsync >/dev/null 2>&1; then
    rsync -a -e 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes' "$daily" "$BACKUP_OFFHOST_DEST" >/dev/null 2>&1 || fail "off-host copy failed (rsync)"
  elif command -v scp >/dev/null 2>&1; then
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=yes "$daily" "$BACKUP_OFFHOST_DEST" >/dev/null 2>&1 || fail "off-host copy failed (scp)"
  else
    fail "neither rsync nor scp is installed"
  fi
fi

log "ok: $(basename "$daily") ($(wc -c < "$daily" | tr -d ' ') bytes)$([ "$local_only" -eq 1 ] && echo ', local only')"
