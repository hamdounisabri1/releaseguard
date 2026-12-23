#!/usr/bin/env bash
# Playwright E2E against an isolated compose stack (SCRUM-103): start it from nothing, test, remove it.
# Needs Docker and openssl, and in frontend/: `pnpm install` and `pnpm exec playwright install chromium`
# (without the first, compose creates frontend/node_modules as root on Linux).
# Arguments go to `playwright test`.
set -euo pipefail

cd "$(dirname "$0")/../.."

# Never interpolate from a .env file; the variables below are all the stack needs.
export COMPOSE_DISABLE_ENV_FILE=1

key_dir=$(mktemp -d)
E2E_KEY_DIR=$key_dir
if command -v cygpath >/dev/null; then E2E_KEY_DIR=$(cygpath -m "$key_dir"); fi
E2E_POSTGRES_PASSWORD=$(openssl rand -hex 16)
E2E_WEBHOOK_SECRET=$(openssl rand -hex 32)
E2E_CLIENT_SECRET=$(openssl rand -hex 20)
export E2E_KEY_DIR E2E_POSTGRES_PASSWORD E2E_WEBHOOK_SECRET E2E_CLIENT_SECRET

dc() {
  docker compose -p releaseguard-e2e \
    -f infra/docker-compose.yml -f infra/docker-compose.e2e.yml "$@"
}

cleanup() {
  status=$?
  trap - EXIT
  trap '' INT TERM  # a second Ctrl+C must not stop the cleanup
  if [ "$status" -ne 0 ]; then dc logs --no-color --tail 100 backend worker fake-github frontend || true; fi
  # The key goes first; again after the stack, in case its bind mount held the folder (Windows).
  rm -rf "$key_dir" || true
  dc down -v --remove-orphans || true
  rm -rf "$key_dir" || true
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

openssl genrsa -out "$key_dir/app.pem" 2048 2>/dev/null

dc down -v --remove-orphans
dc up -d --wait --wait-timeout 600
(cd frontend && pnpm exec playwright test "$@")
