#!/usr/bin/env bash
# ReleaseGuard release deploy (SCRUM-96): the SSH forced command that release.yml runs on the VPS.
#
#   releaseguard-deploy <checkout-dir>            (fixed in authorized_keys)
#   $SSH_ORIGINAL_COMMAND = "<tag> <backend-ref> <worker-ref> <frontend-ref>"   (from the client)
#
# Installed as a copy OUTSIDE the checkout (a tag checkout never changes it), see docs/DEPLOY.md
# § Releases. Everything the client sends is checked against a strict pattern before anything
# runs; any mismatch exits 2 with no git or docker call. Then, under a lock: fetch that one tag
# (forced, so a tag moved upstream never blocks later deploys) and main, refuse a tag whose commit isn't on main (the gate lives here, not in the tagged code), check
# it out detached, keep the last healthy env file and commit (.env.prev and .git/releaseguard-
# deploy.prev-head, not overwritten while the previous deploy failed), pin the three image digests
# in .env, pull, `up -d --wait --no-build` (the `migrate` service runs `alembic upgrade head` first)
# and check https://$SITE_DOMAIN/healthz. Before the checkout, a pg_dump of the running database goes
# to .git/releaseguard-predeploy (3 kept, plus the one taken before a failed deploy, which a retry
# never replaces); a failed dump, a compose error or a stopped db stops the deploy before anything
# changed. Only a first start (no db container) skips the dump. A failure exits non-zero and prints the rollback command,
# which returns to that commit and env file and skips `migrate`.
# No secret is ever printed: only the tag and the image references (public) appear in output.
# The body is in main(), called on the last line, so editing the file while it runs is harmless.
set -euo pipefail
umask 077

readonly TAG_RE='^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$'
readonly REF_PREFIX='ghcr\.io/hamdounisabri1/releaseguard-'
readonly DIGEST_RE='@sha256:[0-9a-f]{64}$'
readonly DOMAIN_RE='^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'

refuse() {
  echo "releaseguard-deploy: refused: $1" >&2
  exit 2
}

# Set KEY=value in the env file (value already validated; written without echoing it).
set_env_value() {
  local key="$1" value="$2" file="$3" tmp
  tmp="$(mktemp "$file.XXXXXX")"
  { grep -v "^${key}=" "$file" || true; } > "$tmp"
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$file"
}

main() {
  local checkout="${1:-}"
  [ $# -eq 1 ] || refuse "expected exactly one argument (the checkout directory)"
  case "$checkout" in /*) ;; *) refuse "the checkout directory must be an absolute path" ;; esac

  local cmd="${SSH_ORIGINAL_COMMAND:-}"
  [[ "$cmd" =~ ^[^[:space:]]+\ [^[:space:]]+\ [^[:space:]]+\ [^[:space:]]+$ ]] \
    || refuse "expected: <tag> <backend-ref> <worker-ref> <frontend-ref>"
  local tag backend_ref worker_ref frontend_ref
  read -r tag backend_ref worker_ref frontend_ref <<< "$cmd"

  [[ "$tag" =~ $TAG_RE ]] || refuse "the tag must look like v1.2.3 or v1.2.3-rc.1"
  [[ "$backend_ref" =~ ^${REF_PREFIX}backend${DIGEST_RE} ]] || refuse "backend reference is not a pinned releaseguard-backend digest"
  [[ "$worker_ref" =~ ^${REF_PREFIX}worker${DIGEST_RE} ]] || refuse "worker reference is not a pinned releaseguard-worker digest"
  [[ "$frontend_ref" =~ ^${REF_PREFIX}frontend${DIGEST_RE} ]] || refuse "frontend reference is not a pinned releaseguard-frontend digest"

  [ -d "$checkout/.git" ] || { echo "releaseguard-deploy: $checkout is not a git checkout" >&2; exit 1; }
  [ -f "$checkout/.env" ] || { echo "releaseguard-deploy: $checkout/.env is missing" >&2; exit 1; }
  cd "$checkout"

  exec 9> "$checkout/.git/releaseguard-deploy.lock"
  flock -w 900 9 || { echo "releaseguard-deploy: another deploy is running" >&2; exit 1; }

  local compose_file="infra/docker-compose.prod.yml"
  # The last healthy state (.env.prev + the commit it ran from) is kept until a deploy succeeds:
  # a retry after a failure must not overwrite it with the failed release's values.
  local failed_marker=".git/releaseguard-deploy.failed" prev_head_file=".git/releaseguard-deploy.prev-head"
  local changed=0
  local predeploy_dir="$checkout/.git/releaseguard-predeploy" prev_dump_file=".git/releaseguard-deploy.prev-dump"
  local healthy_dump=""

  failed() {
    echo "releaseguard-deploy: FAILED at: $1" >&2
    if [ "$changed" -eq 1 ]; then
      : > "$failed_marker"
      local prev_head
      prev_head="$(cat "$prev_head_file" 2> /dev/null || true)"
      if [[ "$prev_head" =~ ^[0-9a-f]{40,64}$ ]] && [ -f .env.prev ]; then
        # --no-deps skips `migrate`: the old image's `alembic upgrade head` can't read a newer schema.
        echo "To roll back to the last healthy release, run on the VPS:" >&2
        echo "  cd $checkout && git checkout --detach $prev_head && cp .env.prev .env && docker compose --env-file .env -f $compose_file pull && docker compose --env-file .env -f $compose_file up -d --wait --no-build --no-deps proxy frontend backend worker" >&2
      else
        echo "No rollback state was kept (.env.prev or the previous commit is missing): check out the previous release tag by hand and restore .env from your backup." >&2
      fi
      if [ -n "$healthy_dump" ]; then
        echo "The database schema is not downgraded; if the old release can't run on it, restore the dump taken before the last healthy release was replaced: $healthy_dump (infra/README.md § Backups)." >&2
      else
        echo "The database schema is not downgraded, and no pre-deploy dump was kept (first start); restore the latest backup if the old release can't run on it (infra/README.md § Backups)." >&2
      fi
    fi
    exit 1
  }

  echo "releaseguard-deploy: deploying $tag"
  git fetch --no-tags origin "+refs/tags/$tag:refs/tags/$tag" +refs/heads/main:refs/remotes/origin/main || failed "git fetch"
  # A refusal changes nothing yet, so it prints no rollback.
  if ! git merge-base --is-ancestor "refs/tags/$tag^{commit}" refs/remotes/origin/main; then
    echo "releaseguard-deploy: refused: $tag is not a commit on main" >&2
    exit 1
  fi
  # A dump of the live database before `migrate` touches it: the schema is never downgraded, so
  # this is what a failed release whose migration the old images can't run on is restored from.
  # Kept in .git/releaseguard-predeploy (mode 700, the 3 newest). A failure changes nothing yet.
  # Fails closed: a compose error, or a db container that exists but isn't running, stops the
  # deploy; only a real first start (no db container at all) skips the dump.
  local db_running db_any
  db_running="$(docker compose --env-file .env -f "$compose_file" ps --status running -q db)" \
    || failed "checking the database container"
  if [ -z "$db_running" ]; then
    db_any="$(docker compose --env-file .env -f "$compose_file" ps -a -q db)" \
      || failed "checking the database container"
    [ -z "$db_any" ] || failed "the db container exists but is not running (start it, then deploy again)"
  fi
  local predeploy_dump=""
  if [ -n "$db_running" ]; then
    mkdir -p "$predeploy_dir" || failed "creating $predeploy_dir"
    # A run killed mid-dump leaves a .partial that pruning never sees (the lock is held here).
    rm -f "$predeploy_dir"/*.partial
    local dump_tmp="$predeploy_dir/rg-predeploy-$tag-$$.dump.partial"
    docker compose --env-file .env -f "$compose_file" exec -T db \
      sh -c 'pg_dump -Fc -U "$POSTGRES_USER" releaseguard' > "$dump_tmp" 2> /dev/null \
      || { rm -f "$dump_tmp"; failed "pre-deploy database dump"; }
    [ -s "$dump_tmp" ] || { rm -f "$dump_tmp"; failed "pre-deploy database dump (empty)"; }
    predeploy_dump="$predeploy_dir/rg-predeploy-$(date -u +%Y%m%dT%H%M%SZ)-$tag-$$.dump"
    mv "$dump_tmp" "$predeploy_dump" || failed "keeping the pre-deploy dump"
    chmod 600 "$predeploy_dump" || failed "keeping the pre-deploy dump"
    echo "releaseguard-deploy: database dumped to $predeploy_dump"
  else
    echo "releaseguard-deploy: no db container yet, so no pre-deploy dump (first start)"
  fi
  # Like .env.prev: while a failed deploy is marked, the dump taken before it (of the schema the
  # last healthy release ran on) stays the one to restore, and pruning never removes it.
  healthy_dump="$(cat "$prev_dump_file" 2> /dev/null || true)"
  if [ ! -e "$failed_marker" ] || [ ! -f "$healthy_dump" ]; then
    healthy_dump="$predeploy_dump"
    if [ -n "$healthy_dump" ]; then
      printf '%s\n' "$healthy_dump" > "$prev_dump_file" || failed "keeping the pre-deploy dump path"
    else
      rm -f "$prev_dump_file"
    fi
  fi
  if [ -d "$predeploy_dir" ]; then
    # shellcheck disable=SC2012
    { ls -1t "$predeploy_dir" | grep -E '^rg-predeploy-.*\.dump$' || true; } | tail -n +4 | while read -r old; do
      [ "$predeploy_dir/$old" = "$healthy_dump" ] || rm -f "${predeploy_dir:?}/$old"
    done
  fi

  local head_now
  head_now="$(git rev-parse --verify HEAD)" && [ -n "$head_now" ] || failed "reading the current commit"
  git checkout --detach "refs/tags/$tag" || failed "git checkout $tag"
  changed=1

  if [ ! -e "$failed_marker" ] || [ ! -f .env.prev ] || [ ! -s "$prev_head_file" ]; then
    cp -p .env .env.prev || failed "keeping .env.prev"
    chmod 600 .env.prev
    printf '%s\n' "$head_now" > "$prev_head_file" || failed "keeping the previous commit"
  fi
  set_env_value BACKEND_IMAGE "$backend_ref" .env || failed "setting BACKEND_IMAGE"
  set_env_value WORKER_IMAGE "$worker_ref" .env || failed "setting WORKER_IMAGE"
  set_env_value FRONTEND_IMAGE "$frontend_ref" .env || failed "setting FRONTEND_IMAGE"

  docker compose --env-file .env -f "$compose_file" pull || failed "docker compose pull"
  docker compose --env-file .env -f "$compose_file" up -d --wait --no-build || failed "docker compose up"

  local domain
  domain="$({ grep -E '^SITE_DOMAIN=' .env || true; } | tail -n 1 | cut -d= -f2-)"
  [[ "$domain" =~ $DOMAIN_RE ]] || failed "SITE_DOMAIN in .env is missing or not a host name"
  curl -fsS --retry 5 --retry-all-errors --retry-delay 3 "https://$domain/healthz" || failed "health check on /healthz"
  rm -f "$failed_marker"

  echo
  echo "releaseguard-deploy: $tag is up and healthy"
}

main "$@"
