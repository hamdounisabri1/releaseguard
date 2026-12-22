#!/usr/bin/env bash
# One-command install of ReleaseGuard from a clone (SCRUM-132).
#
#   ./setup.sh [--domain <host>] [--no-start]
#
# Checks Docker, the Compose plugin and that ports 80/443 are free, asks only for the domain
# (default localhost), writes .env
# from .env.example with fresh random secrets (chmod 600), starts the production stack and prints
# the setup URL and where the first-run setup token is. Never overwrites an existing .env and
# never prints a secret. --no-start writes .env and stops (tests).
set -euo pipefail
# The C locale makes [A-Za-z] in the domain check ASCII only.
export LC_ALL=C

here="$(cd "$(dirname "$0")" && pwd)"
cd "$here"

domain=""
start=1
while [ $# -gt 0 ]; do
  case "$1" in
    --domain)
      [ $# -ge 2 ] || { echo "error: --domain needs a value" >&2; exit 1; }
      domain="$2"
      shift 2
      ;;
    --no-start)
      start=0
      shift
      ;;
    -h | --help)
      echo "usage: ./setup.sh [--domain <host>] [--no-start]"
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

# 1. Docker and the Compose plugin: nothing is written when either is missing.
if ! command -v docker > /dev/null 2>&1 || ! docker version > /dev/null 2>&1; then
  echo "error: Docker is missing or its daemon isn't running. Install Docker Engine and start it, then run ./setup.sh again." >&2
  exit 1
fi
if ! docker compose version > /dev/null 2>&1; then
  echo "error: the Docker Compose plugin is missing ('docker compose version' failed). Install it (https://docs.docker.com/compose/install/), then run ./setup.sh again." >&2
  exit 1
fi

# 2. Never overwrite an existing .env.
if [ -e .env ]; then
  {
    echo "error: .env already exists; refusing to overwrite it."
    echo "  To retry starting the stack with it: docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait"
    echo "  To start a new install, first delete the old stack and its data, which hold the old database"
    echo "  password: docker compose --env-file .env -f infra/docker-compose.prod.yml down -v"
    echo "  then move .env away and run ./setup.sh again."
  } >&2
  exit 1
fi
[ -f .env.example ] || { echo "error: .env.example not found next to setup.sh" >&2; exit 1; }

# 3. The domain: from --domain or a prompt; a strict host name only.
if [ -z "$domain" ]; then
  read -r -p "Domain ReleaseGuard will be served on [localhost]: " domain || domain=""
  domain="${domain:-localhost}"
fi
host_re='^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$'
# The glob refuses any other character first (newlines included), whatever the regex engine does.
bad_char=0
case "$domain" in *[!A-Za-z0-9.-]*) bad_char=1 ;; esac
if [ "$bad_char" -eq 1 ] || [ "${#domain}" -gt 253 ] || ! [[ "$domain" =~ $host_re ]]; then
  echo "error: '$domain' isn't a valid host name (letters, digits, dots and hyphens only)." >&2
  exit 1
fi

# 3b. Ports 80 and 443: Caddy serves https://$domain and gets its certificate there. Checked before
# anything is written, so a clash costs nothing; skipped where `ss` doesn't exist (macOS, Git Bash),
# and with --no-start.
if [ "$start" -eq 1 ] && command -v ss > /dev/null 2>&1; then
  busy="$(ss -ltnpH '( sport = :80 or sport = :443 )' 2> /dev/null || true)"
  if [ -n "$busy" ]; then
    # The process name shows only when ss may see it (the same user, or root).
    proc="$(grep -o 'users:(("[^"]*"' <<< "$busy" | head -n 1 | cut -d'"' -f2 || true)"
    {
      echo "error: port 80 or 443 is already in use${proc:+ by '$proc'}. ReleaseGuard's web server (Caddy) needs both to serve https://$domain and get its certificate."
      echo "  See what holds them: sudo ss -ltnp '( sport = :80 or sport = :443 )'"
      echo "  If it's a web server you no longer need (nginx, apache2): sudo systemctl disable --now nginx"
      echo "  Nothing was written; run ./setup.sh again once both ports are free."
    } >&2
    exit 1
  fi
fi

# 4. Write .env.tmp, then move it into place.
umask 077
tmp=".env.tmp"
trap 'rm -f "$tmp" "$tmp.new"' EXIT
cp .env.example "$tmp"
chmod 600 "$tmp"

# set_env KEY VALUE: replace a `KEY=` or `# KEY=` line (first match), or append. The value goes
# through the environment, so no character in it is special.
set_env() {
  SETENV_KEY="$1" SETENV_VALUE="$2" awk '
    BEGIN { k = ENVIRON["SETENV_KEY"]; v = ENVIRON["SETENV_VALUE"]; done = 0 }
    {
      if (!done && (index($0, k "=") == 1 || index($0, "# " k "=") == 1)) {
        print k "=" v; done = 1
      } else { print }
    }
    END { if (!done) print k "=" v }
  ' "$tmp" > "$tmp.new"
  mv "$tmp.new" "$tmp"
}

hex() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
pg_password="$(hex 24)"
enc_key="$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
webhook_secret="$(hex 32)"

set_env ENV production
set_env SITE_ORIGIN "https://$domain"
set_env SITE_DOMAIN "$domain"
set_env CORS_ORIGINS ""
set_env NEXT_PUBLIC_API_BASE_URL ""
set_env POSTGRES_USER releaseguard
set_env POSTGRES_PASSWORD "$pg_password"
set_env DATABASE_URL "postgresql+psycopg://releaseguard:$pg_password@db:5432/releaseguard"
set_env SECRETS_ENCRYPTION_KEY "$enc_key"
set_env GITHUB_WEBHOOK_SECRET "$webhook_secret"
set_env HEALTH_CHECK_ALLOW_PRIVATE false

chmod 600 "$tmp"
# -n never replaces a .env that appeared since the check above; then $tmp is still there.
mv -n "$tmp" .env
if [ -e "$tmp" ]; then
  echo "error: .env appeared while setup.sh ran; left it untouched." >&2
  exit 1
fi
trap - EXIT
echo "Wrote .env (mode 600) with new random secrets. Back up SECRETS_ENCRYPTION_KEY with it."

compose=(docker compose --env-file .env -f infra/docker-compose.prod.yml)

# 5. Start the stack. The long-running services are named, so --wait never judges the one-shot
# `migrate` (which exits by design); they still wait for it and for db through depends_on.
if [ "$start" -eq 1 ]; then
  if ! "${compose[@]}" up -d --build --wait proxy backend worker frontend; then
    {
      echo
      echo "error: the stack didn't start. .env is kept: its database password is already in the db volume."
      echo "  See why: docker compose --env-file .env -f infra/docker-compose.prod.yml logs"
      echo "  Fix it, then retry: docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait"
      echo "  Don't move .env away unless you also run '... down -v' first (it deletes the data)."
    } >&2
    exit 1
  fi
fi

# 6. Where to go next.
echo
echo "ReleaseGuard setup page: https://$domain/setup"
echo "The first-run setup token is printed once by the backend. Read it with:"
echo "  docker compose --env-file .env -f infra/docker-compose.prod.yml logs backend | grep \"first-run setup token\""
if [ "$domain" = "localhost" ]; then
  echo "Note: localhost uses Caddy's local CA, so the browser warns about the certificate until you trust it."
fi
