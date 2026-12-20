# worker/

Entrypoint and container definition for the **worker process**. The worker shares the backend code: its job runner, job handlers and sweeps live in [`backend/app/worker/`](../backend/README.md), not here.

The production image is [`Dockerfile`](Dockerfile) (SCRUM-93): the same multi-stage build as the backend image (the `uv` environment is built in one stage and copied into a slim, pinned runtime that runs as the non-root user 10001), with `CMD ["python", "-m", "app.worker"]`, no published port and no healthcheck (the worker records its own heartbeat in the database). Its build context is `backend/`, because it ships the backend code:

```bash
docker build -f worker/Dockerfile -t releaseguard-worker backend
```

For development, run it from source: `cd backend && uv run python -m app.worker` (SCRUM-41); the local compose stack runs it as the `worker` service. CI builds and scans the image in the `images` job.

The worker is the only process that makes outbound calls (GitHub, the LLM provider, health URLs). It runs one async loop over the Postgres `jobs` table (`FOR UPDATE SKIP LOCKED`) plus interval sweeps; see [ADR-0004](../docs/adr/0004-postgres-jobs-table.md).

Rules: [backend.md](../.claude/rules/backend.md) · [infra.md](../.claude/rules/infra.md)
