# infra/reverse-proxy/

Caddy for the production stack ([`../docker-compose.prod.yml`](../docker-compose.prod.yml), SCRUM-94). The `Caddyfile` serves **one origin** with automatic TLS:

| Path | Goes to |
|---|---|
| `/api/*` | `backend:8000` (including `/api/v1/github/webhooks` and `/api/v1/releases/ci`) |
| `/healthz` | `backend:8000` (the deploy check) |
| everything else | `frontend:3000` |

- `SITE_DOMAIN` is the only value the proxy reads (compose interpolation; the proxy has no `env_file`). A public name gets a Let's Encrypt certificate; `localhost` gets one from Caddy's local CA.
- The proxy has the fixed address `172.30.0.10` on the `edge` network; the backend's `TRUSTED_PROXIES` names exactly it, so only Caddy can set `X-Forwarded-For`.
- No path stripping and no CORS (ADR-0007). See [infra.md](../../.claude/rules/infra.md).
