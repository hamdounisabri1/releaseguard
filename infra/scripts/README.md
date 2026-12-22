# infra/scripts/

| Script | What | Ticket |
|---|---|---|
| [`webhook_echo.py`](webhook_echo.py) | Development stand-in for `POST /api/v1/github/webhooks` on `127.0.0.1:8000` (the backend serves the real endpoint since SCRUM-45; use this to check the tunnel alone): checks the HMAC on the raw bytes and logs only metadata. Used with the smee tunnel until the real endpoint exists. Steps: [GITHUB_APP_SETUP.md § Run the webhook tunnel](../../docs/GITHUB_APP_SETUP.md#run-the-webhook-tunnel) | SCRUM-9 |
| [`backup.sh`](backup.sh) | `pg_dump` of the compose `db`, 7 daily + 4 weekly kept, off-host copy to `BACKUP_OFFHOST_DEST` (`--local-only` to skip); failures exit non-zero and log to stderr and `backup.log`. Procedure: [infra/README.md § Backups](../README.md#backups) | SCRUM-97 |
| [`restore.sh`](restore.sh) | Restores a dump into a scratch Postgres container, runs `alembic current` and prints row counts; removes the scratch container on exit | SCRUM-97 |
| [`deploy.sh`](deploy.sh) | The release deploy, run as the SSH forced command by `release.yml`: validates `<tag> <backend-ref> <worker-ref> <frontend-ref>` (exit 2 otherwise), then fetches the tag, pins the digests in `.env`, `pull`, `up -d --wait --no-build`, checks `/healthz`; a failure prints the rollback. Installed as a copy outside the checkout. Procedure: [infra/README.md § Release](../README.md#release) | SCRUM-96 |
