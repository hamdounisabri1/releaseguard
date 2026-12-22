# Deploying ReleaseGuard to the VPS

Runbook for the production instance at `https://82-29-178-168.sslip.io` (VPS `82.29.178.168`, user `sabri`, SSH key login). The stack is the production compose file (`infra/docker-compose.prod.yml`, see [infra/README.md](../infra/README.md)): Caddy on one origin, backend, worker, frontend, Postgres on an internal network.

## 1. Free ports 80 and 443

Caddy needs both ports. On this VPS a host nginx (it served the `techtaksolutions` site) held them, so it was stopped and disabled by the owner (2026-12-22):

```bash
sudo ss -ltnp '( sport = :80 or sport = :443 )'   # who holds them
sudo systemctl stop nginx && sudo systemctl disable nginx
```

That site is down until it is moved behind ReleaseGuard's Caddy or elsewhere. Check with `ss -ltn | grep -E ':(80|443) '` that nothing is left.

## 2. Bootstrap

```bash
ssh sabri@82.29.178.168
git clone https://github.com/hamdounisabri1/releaseguard ~/releaseguard
cd ~/releaseguard
./setup.sh --domain 82-29-178-168.sslip.io      # builds and starts the stack (a few minutes)
curl -fsS https://82-29-178-168.sslip.io/healthz   # {"status":"ok"}
stat -c %a .env                                  # 600
```

`setup.sh` writes `.env` from `.env.example` with fresh random secrets (database password, `SECRETS_ENCRYPTION_KEY`, webhook secret), the domain and `SITE_ORIGIN`; it refuses to overwrite an existing `.env`. Nothing else is set by hand: the GitHub App credentials are created in step 4 and stored encrypted in Postgres (ADR-0009), not in `.env`. Back up `.env` (the encryption key in it is needed to read them). Never commit it.

## 3. First-run setup

Open `https://82-29-178-168.sslip.io/setup`. The backend prints the one-time setup token once on start; show it on the VPS with:

```bash
cd ~/releaseguard
docker compose --env-file .env -f infra/docker-compose.prod.yml logs backend | grep "first-run setup token"
```

Enter the token and create the first Admin. Don't paste the token anywhere else; it is single use.

## 4. Create the GitHub App

On the `/setup` page (or Settings, GitHub) choose **Create GitHub App**. GitHub shows the manifest for a **personal account**: confirm it. The worker converts the code and stores the credentials encrypted; the webhook URL is `https://82-29-178-168.sslip.io/api/v1/github/webhooks`. Then **install** the App on the `taskflow` repository only. Dev-App background: [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md).

## 5. Check

- Settings, System status: database, worker heartbeat and GitHub show reachable.
- Settings, GitHub: the installation is `active` and lists `taskflow`.
- No secret in the repository or logs: `pre-commit run gitleaks --all-files`.

## Operating

```bash
docker compose --env-file .env -f infra/docker-compose.prod.yml ps
docker compose --env-file .env -f infra/docker-compose.prod.yml logs -f backend worker
```
