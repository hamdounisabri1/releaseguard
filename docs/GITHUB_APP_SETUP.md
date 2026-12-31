# GitHub App setup

ReleaseGuard talks to GitHub only through a **GitHub App**. The worker uses it to dispatch TaskFlow's `deploy.yml` and read run status. GitHub sends `workflow_run` webhooks back to it. There are two Apps, and they never share keys or secrets:

| App | Used by | Webhook URL | Ticket |
|---|---|---|---|
| **Development** | Local stack on your machine | A smee.io channel (or a cloudflared tunnel) forwarding to `http://localhost:8000/api/v1/github/webhooks` | SCRUM-8 (registration), SCRUM-9 (tunnel) |
| **Production** | The VPS demo | `https://<host>/api/v1/github/webhooks` | SCRUM-95 |

What a repository needs once the App is installed: [CONNECT_YOUR_REPOSITORY.md](CONNECT_YOUR_REPOSITORY.md).

Design background: [guide §10.4](DEVELOPMENT_LIFECYCLE.md#104-github-app), [`security.md`](../.claude/rules/security.md#github-and-webhooks), [ADR-0005](adr/0005-single-deploy-workflow.md).

## The contract (both Apps)

| Setting | Value | Why |
|---|---|---|
| Repository permissions | **Actions: Read and write** · **Contents: Read and write** · **Pull requests: Read and write** · **Workflows: Read and write** · **Metadata: Read-only** | Dispatch `deploy.yml`, read runs and job logs, read the workflow file. Contents, Pull requests and Workflows write will be used only by the setup pull request job's repository-scoped token (SCRUM-119), enforced in code ([ADR-0008](adr/0008-github-app-permissions-for-setup-pull-requests.md)). No Administration, Secrets or Environments. Metadata is mandatory |
| Organization and account permissions | **None** | |
| Subscribed events | **Workflow run** only | Status sync. No `push`, `deployment` or `check_run` |
| Where it can be installed | **Only on this account** | |
| Installed on | **`taskflow` only** (Only select repositories) | Least privilege. Never "All repositories" |
| **Request user authorization (OAuth) during installation** | **On**, with the Callback URL set to the Settings → GitHub page | Proves who installed (SCRUM-113): the install callback's `installation_id` comes from a browser redirect anyone can craft, so the worker exchanges GitHub's OAuth `code` for a user token, links the installation only if that user controls it (it's their personal account, or they administer every repository the installation covers), then revokes the token. The App never acts as a user otherwise, and the token is never stored |
| Device flow, Expire user authorization tokens | Off / default | Unused |
| Client secret | Generated, **outside the repo** (`GITHUB_APP_CLIENT_SECRET`) | With the Client ID, exchanges the install callback's code (worker only) |
| Webhook secret | 32 random bytes, hex | HMAC-SHA256 check of `X-Hub-Signature-256` |
| Private key | A `.pem` file **outside the repo** | Signs the App JWT that is exchanged for installation tokens |

Anything beyond this table is a defect. If a later feature seems to need another permission or event, write an ADR first.

## Register the development App

Takes about 15 minutes. Do it in a browser signed in as the account that owns `taskflow`.

### 1. Create a webhook channel
Open <https://smee.io/new> and copy the channel URL (`https://smee.io/<random>`). The client that forwards it to your machine is in [Run the webhook tunnel](#run-the-webhook-tunnel). smee.io **does not store** events: anything delivered while no client is connected is lost, although GitHub records it as delivered. Use **Redeliver** to get it again.

> The smee URL is not a secret, but anyone who has it can read the payloads. That is acceptable here because `taskflow` is public and every delivery is still HMAC-verified. Never point a smee channel at a private repository's App.

### 2. Generate the webhook secret
In a terminal, generate it and keep the window open (you paste it twice: into GitHub, then into `.env`):

```powershell
py -3 -c "import secrets; print(secrets.token_hex(32))"
```

### 3. Fill in the form
Go to **Settings → Developer settings → GitHub Apps → New GitHub App** (<https://github.com/settings/apps/new>).

| Field | Value |
|---|---|
| GitHub App name | `releaseguard-dev-<your-login>` (names are global, max 34 characters) |
| Description | `ReleaseGuard development App (local stack). Dispatches deploy.yml and receives workflow_run events.` |
| Homepage URL | The `releaseguard` repository URL |
| Callback URL | The **Settings → GitHub** page: `http://localhost:3000/settings/github` in local dev (`https://<host>/settings/github` on the VPS). After the install GitHub asks the Admin to authorize the App, then redirects here with `?code=…&installation_id=…&setup_action=…&state=…`. The page posts them to `POST /api/v1/integrations/github/callback` with the Admin's session; the backend accepts the `state` only from that session's own **Connect** (SCRUM-113) |
| Expire user authorization tokens | leave the default (the worker revokes the token right after its one check) |
| Request user authorization (OAuth) during installation | **checked** (SCRUM-113). GitHub then asks the installer to authorize the App and redirects to the Callback URL with a `code` |
| Enable Device Flow | **unchecked** |
| Setup URL | *empty* (with OAuth during installation checked, GitHub sends the Admin to the Callback URL after the authorization step). Set `GITHUB_APP_SLUG` to the App's URL name so the page's **Connect** button opens the install page |
| Webhook: Active | **checked** |
| Webhook URL | the smee channel URL from step 1 |
| Webhook secret | the value from step 2 |
| SSL verification | **Enabled** |
| Repository permissions | Actions **Read and write**, Contents **Read and write**, Pull requests **Read and write**, Workflows **Read and write**, Metadata **Read-only** (preselected). Everything else **No access** |
| Organization permissions | all **No access** |
| Account permissions | all **No access** |
| Subscribe to events | **Workflow run** only (the checkbox appears once Actions is selected) |
| Where can this GitHub App be installed? | **Only on this account** |

Click **Create GitHub App**.

### 4. Note the App ID and generate the private key
On the App's **General** page:
1. Copy the **App ID** (a number). It goes in `.env` as `GITHUB_APP_ID`. It is not secret. Copy the **Client ID** too (`Iv23…`, also not secret): it goes in `.env` as `GITHUB_APP_CLIENT_ID`. Note the App's **URL name**, the `<slug>` in the page's public link `https://github.com/apps/<slug>`, for `GITHUB_APP_SLUG`.
2. Under **Private keys**, click **Generate a private key**. The browser downloads `<app-name>.<date>.private-key.pem`.
3. Move the file out of `Downloads` into a folder **outside any repository**, and make it readable only by you:

   ```powershell
   $dir = "$HOME\.releaseguard"
   New-Item -ItemType Directory -Force $dir | Out-Null
   Move-Item "$HOME\Downloads\releaseguard-dev-*.private-key.pem" "$dir\github-app-dev.pem"
   icacls "$dir\github-app-dev.pem" /inheritance:r /grant:r "$($env:USERNAME):(R)"
   ```

   On Linux or macOS: `~/.releaseguard/github-app-dev.pem` with `chmod 600`. If the compose stack already ran, Docker may have created `~/.releaseguard` owned by root (Linux); `sudo chown "$USER" ~/.releaseguard` first.

Never copy the key into the repository, a chat, a Jira comment or a screenshot. `.gitignore` ignores `*.pem` as a backstop, not as the plan.

4. Under **Client secrets**, click **Generate a new client secret** and copy it straight into `.env` as `GITHUB_APP_CLIENT_SECRET` (GitHub shows it once). Same rules as the key: never in the repository, a chat or a screenshot. Without the Client ID and secret, the worker leaves installation checks `pending`.

### 5. Install it on `taskflow` only
In the App's sidebar, click **Install App** → **Install** next to your account → **Only select repositories** → pick **`taskflow`** → **Install**.

The browser lands on `https://github.com/settings/installations/<installation-id>`. The id doesn't go in `.env`: the backend stores it in `integrations.installation_id` once the install callback exists. Note it anyway, for testing before then.

### 6. Fill in your local `.env`
Copy `.env.example` to `.env` (git-ignored) if you haven't already, then set:

```dotenv
GITHUB_APP_ID=<App ID from step 4>
GITHUB_APP_PRIVATE_KEY_PATH=C:/Users/<you>/.releaseguard/github-app-dev.pem
GITHUB_APP_CLIENT_ID=<Client ID from step 4>
GITHUB_APP_CLIENT_SECRET=<client secret from step 4>
GITHUB_APP_SLUG=<URL name from step 4>
GITHUB_WEBHOOK_SECRET=<value from step 2>
```

Use forward slashes in the path. Close the terminal from step 2. **Connect** needs all three of `GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID` and `GITHUB_APP_CLIENT_SECRET`.

If you run the compose stack, recreate the services after every `.env` change: `docker compose -f infra/docker-compose.yml up -d --force-recreate backend worker`. Compose reads `.env` only when it creates a container, so `restart` keeps the old values. The compose worker mounts the key's folder (`~/.releaseguard`, or `GITHUB_APP_KEY_DIR` set in the shell or `infra/.env`) read-only and reads the key by its file name, so the host path in `.env` works unchanged.

## Verify

1. **Permissions and events** (read from the GitHub API, no secrets involved):

   ```bash
   gh api apps/<app-slug> --jq '{permissions, events}'
   ```

   (No leading slash: Git Bash on Windows rewrites `/apps/…` into a filesystem path.)

   Expected output, exactly:

   ```json
   {"events":["workflow_run"],"permissions":{"actions":"write","contents":"write","metadata":"read","pull_requests":"write","workflows":"write"}}
   ```

   Any extra key in `permissions` or `events` fails the check: edit the App (**Permissions & events**) and remove it.
2. **Installation scope:** <https://github.com/settings/installations> → **Configure** next to the App shows **Only select repositories: `taskflow`**.
3. **Nothing leaked into the repo:** `git status` is clean apart from intended changes, `git ls-files '*.pem'` prints nothing, and the pre-commit gitleaks hook passes on every commit. For a full-history scan on demand, use a gitleaks binary: `gitleaks git --redact .`.
4. **Connect proves ownership:** Settings → GitHub → **Connect GitHub** → install on `taskflow` → **Authorize**. The page shows "Checking with GitHub", then **Connected** with your account. Installing on an organization needs you to be an admin of every repository you select; otherwise it ends "Couldn't be verified". Opening `http://localhost:3000/settings/github?installation_id=1` by hand links nothing (the page says the link didn't come from a Connect started here). If GitHub returns without `state` or `code`, check that OAuth during installation is checked and that the Callback URL is the Settings page.
5. **Webhook reaches your machine:** follow [Run the webhook tunnel → Verify](#verify-a-real-delivery). Note that **Recent deliveries** shows a green tick (smee.io answered 200) whether or not anything on your machine received the event; only the receiver's log proves it arrived.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Settings → GitHub: "The GitHub App isn't fully configured: `<NAME>` is empty…" (409 `github_app_not_configured`) | The named settings are empty **in the running backend**. Set them in `.env`. On the compose stack, recreate (`up -d --force-recreate backend worker`): a `restart` keeps the old environment. `details.missing` in the response lists the same names |
| The page stays on "Checking with GitHub" | The worker isn't verifying. Its log shows `GitHub App private key unreadable` (on compose, the key isn't in `~/.releaseguard`: set `GITHUB_APP_KEY_DIR` to its folder and recreate the worker), or a warning that `github.verify_installation` isn't registered (the client ID or secret is empty in the worker) |
| "Couldn't be verified" | The installing user doesn't control the installation (see [Verify](#verify) step 4), or the code expired (more than 10 minutes on GitHub). Connect again |

## Create the App from ReleaseGuard (manifest flow)

An Admin can let ReleaseGuard register the App instead of the steps above (SCRUM-130, SCRUM-143, [ADR-0009](adr/0009-encrypted-instance-settings-and-setup-token.md)). It needs `SECRETS_ENCRYPTION_KEY` and no App configured in `.env` or in the store.

1. `POST /api/v1/integrations/github/app/manifest` returns the manifest (the permissions in the contract above, `workflow_run` only) and a one-time `state`. When ReleaseGuard runs on `localhost`, `127.0.0.1` or `::1`, the manifest has no webhook and no `workflow_run` subscription, because GitHub refuses a local webhook URL even when the hook is inactive; the reconcile sweep updates deployments instead. The browser posts the manifest to GitHub, you confirm, and GitHub redirects back with a `code`.
2. `POST /api/v1/integrations/github/app/callback` claims the `state` and queues the `github.convert_app_manifest` job.
3. The worker exchanges the `code` with GitHub (`POST /app-manifests/{code}/conversions`, the one GitHub call with no token), checks the answer, and stores the App id, slug, client id, client secret, private key and webhook secret (none on localhost, where the App has no webhook) **encrypted** in `instance_settings`, with the audit entry `github_app.created` (the app id and slug only). The registration (`GET /api/v1/integrations/github/app`) ends `succeeded`, or `failed` with `already_configured`, `encryption_key_missing`, `code_expired` or `conversion_failed`.
4. The API and the worker re-read the store every 15 seconds, so the App is used without a restart. `.env` values still win over stored ones, and `GITHUB_APP_PRIVATE_KEY_PATH` wins over a stored key (the same `GITHUB_APP_PRIVATE_KEY` variable can hold the PEM itself).

**Known limit:** GitHub's `code` is single use and valid for one hour. If the worker crashes, or the call times out, after GitHub accepted the conversion but before the credentials were committed, the retry gets 404 and the registration ends `failed` / `code_expired`. The App then exists on GitHub with credentials ReleaseGuard never saw: delete it in GitHub (Settings → Developer settings → GitHub Apps) and start the flow again. The job never sends a spent code twice for a finished registration.

## Grant the setup pull request permissions (Apps created by hand)

An App created before ADR-0008 has the old permissions (an App made by the manifest flow already has them). Change them by hand:

Accept them only when you are about to open a setup pull request (SCRUM-119): only that job uses them, and they widen what a leaked key can do (keep the ADR-0008 mitigations in place).

1. GitHub → Settings → Developer settings → GitHub Apps → your development App → **Permissions & events**.
2. Set Contents, Pull requests and Workflows to **Read and write**. Leave Administration, Secrets and Environments at **No access**. Save.
3. GitHub emails the installation's owner and shows a banner. Open <https://github.com/settings/installations> → **Configure** next to the App → **Review request** → **Accept new permissions**. Until you do, the installation token keeps the old permissions: dispatch and webhooks still work, and the setup pull request job reports `needs_permission` and writes nothing.
4. Check with [Verify](#verify) step 1.

## Run the webhook tunnel

**Tool: smee.io** (SCRUM-9). The development App's webhook URL is a smee channel, so it never changes between sessions. A client on your machine holds an open connection to the channel and replays each event as a POST to the local endpoint. cloudflared is the fallback for one case (see [Signatures through smee](#signatures-through-smee)).

| | smee.io (default) | cloudflared quick tunnel (fallback) |
|---|---|---|
| Public URL | Stable channel URL, set once in the App | New random `*.trycloudflare.com` URL on every start; update the App's webhook URL each time |
| Body bytes | Re-serialized JSON (see below) | Byte-exact |
| Tunnel down | smee.io still answers 200; the event is **lost** (Redeliver it) | GitHub records a failed delivery; Redeliver it |
| Install | Node only (`npx`) | `winget install Cloudflare.cloudflared` |

### Start
Two terminals. The receiver is the backend's own endpoint (SCRUM-45), which reads `GITHUB_WEBHOOK_SECRET` from `.env` and answers `{"outcome": …}` for every signed delivery (401 for a bad signature). The stand-in [`infra/scripts/webhook_echo.py`](../infra/scripts/webhook_echo.py) still works for checking the tunnel alone: it logs only event, delivery id, action, size and the HMAC result, never the body or the secret.

```powershell
# Terminal 1: the receiver on http://127.0.0.1:8000/api/v1/github/webhooks
#   the backend, which reads the secret from .env
cd backend; uv run uvicorn app.main:app --reload --no-proxy-headers
#   or, to check the tunnel alone, the stand-in (paste the secret only into this terminal)
#   $env:GITHUB_WEBHOOK_SECRET = "<value from your .env>"; py -3 infra/scripts/webhook_echo.py

# Terminal 2: the tunnel (pinned client version; Node is enough, no global install)
npx -y smee-client@5.0.0 --url https://smee.io/<your-channel> --target http://127.0.0.1:8000/api/v1/github/webhooks
```

The client prints `Connected to https://smee.io/<your-channel>`, then one `POST … - <status>` line per forwarded event.

### Stop
`Ctrl+C` in both terminals. Stop the stand-in before starting the backend, since both use port 8000.

### Verify a real delivery
1. Start both terminals as above.
2. App settings → **Advanced → Recent deliveries**. Open any delivery (the installation event, or a `workflow_run` from a `taskflow` run; push a commit to `taskflow` if the list is empty) and click **Redeliver**.
3. The smee client prints `POST http://127.0.0.1:8000/api/v1/github/webhooks - 202`, and the receiver prints `event=… delivery=<the GUID shown in GitHub> … signature=valid`.

`signature=INVALID` means the secret in terminal 1 doesn't match the App's (fix it), or the payload hit the smee limitation below.

### Tunnel down (failure path)
- **Client stopped:** smee.io still returns 200 to GitHub, so the delivery shows as delivered, but it reached nothing. **Receiver stopped, client running:** the client logs `TypeError: fetch failed … ECONNREFUSED 127.0.0.1:8000` and the event is dropped.
- Either way: restart what was down, then **Redeliver** the affected deliveries from **Recent deliveries** (GitHub keeps them for 3 days). The same delivery GUID comes back, so the real endpoint's `X-GitHub-Delivery` de-duplication handles a redelivery of something it already processed.
- In the product, lost `workflow_run` events are also recovered by the reconcile sweep ([guide §10.3](DEVELOPMENT_LIFECYCLE.md#103-dispatch-inputs-correlation-and-callbacks)), so the tunnel is never the only path. In local dev, Redeliver is quicker.

### Signatures through smee
smee forwards `JSON.stringify(JSON.parse(body))`, not the original bytes. Tested 24 Nov 2026 with smee-client 5.0.0: compact JSON with raw UTF-8 and emoji keeps a valid `X-Hub-Signature-256`. `\uXXXX` and `\/` escapes, integers above 2^53, and floats such as `1.0` are rewritten, so the HMAC fails. GitHub sends compact JSON, so normal deliveries verify. If one delivery fails with `signature=INVALID` while others pass, replay it through cloudflared before debugging the endpoint:

```powershell
cloudflared tunnel --url http://127.0.0.1:8000
# set the App's webhook URL to https://<printed-host>.trycloudflare.com/api/v1/github/webhooks, Redeliver,
# then set it back to the smee channel URL
```

Never weaken the endpoint's HMAC check to make a tunnel work.

## Rotation and incidents

| Event | Do this |
|---|---|
| Private key exposed (committed, pasted, sent) | Immediately: App page → **Private keys** → **Delete** the exposed key, then generate a new one and update the file. Deleting the key revokes it; rewriting git history does not |
| Routine key rotation | Generate a second key, switch `GITHUB_APP_PRIVATE_KEY_PATH` to it, restart backend and worker, then delete the old key in GitHub |
| Webhook secret exposed or rotated | Generate a new one, set it in the App (**General → Webhook secret**) and in `.env`, then restart the backend. Deliveries signed with the old secret are rejected with 401 |
| Client secret exposed or rotated | **General → Client secrets** → generate a new one, update `GITHUB_APP_CLIENT_SECRET`, restart the worker, then delete the old secret in GitHub |
| Machine lost or reinstalled | Delete all the dev App's private keys and client secrets in GitHub and generate new ones |

## Production App (SCRUM-95)

A production installation creates its App with the [manifest flow](#create-the-app-from-releaseguard-manifest-flow): **Create GitHub App** on `/setup` or in **Settings → GitHub** (see [SELF_HOSTING.md](SELF_HOSTING.md)).

- Leave the `GITHUB_APP_*`, `GITHUB_OAUTH_*` and `GITHUB_WEBHOOK_SECRET` variables empty in the production `.env`: with an App configured there, **Create GitHub App** is refused (409 `github_app_configured`).
- GitHub generates the webhook secret, private key and client secret, and ReleaseGuard stores them encrypted under `SECRETS_ENCRYPTION_KEY`. No key file is copied to the server or mounted into a container.
- The production App is its own App. **Never reuse the development values.**
