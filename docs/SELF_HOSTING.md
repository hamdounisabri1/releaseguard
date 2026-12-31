# Self-hosting ReleaseGuard

This guide takes you from a fresh clone to a running ReleaseGuard with its own GitHub App. You don't need to know the project. All commands run from the root of the clone, in a POSIX shell (bash). On Windows, run them in Git Bash (installed with Git for Windows), not in PowerShell or Command Prompt.

## 1. Before you start

You need:

- Docker Engine with the Compose plugin (`docker compose version` answers) and `git`.
- A server with ports 80 and 443 free.
- A DNS name that already resolves to that server, with ports 80 and 443 reachable from the internet, so the built-in proxy (Caddy) can get a certificate. For a trial on your own computer, use `localhost` instead and read [On localhost](#on-localhost).
- A GitHub account. It must be the owner of the repositories you want to deploy (your personal account, or an organization where you can create GitHub Apps).

## 2. Install

```bash
git clone https://github.com/hamdounisabri1/releaseguard
cd releaseguard
./setup.sh --domain releaseguard.example.com
```

Use your own name, without `https://`. `setup.sh` checks Docker and the ports, writes `.env` with new random secrets, builds the images and starts the stack. The first build takes several minutes. Nothing in `.env` needs editing by hand to install.

Expected: it ends with `ReleaseGuard setup page: https://<host>/setup`.

**Back up `.env` now**, somewhere off this server. It holds `SECRETS_ENCRYPTION_KEY`; without that key the stored GitHub credentials can't be read.

## 3. Get the setup token

The backend prints a one-time setup token at start-up. Read the latest one:

```bash
docker compose --env-file .env -f infra/docker-compose.prod.yml logs backend | grep "first-run setup token" | tail -n 1
```

Use the last matching line: a backend restart before setup is finished can issue a new token, which replaces the earlier one. The token works once. If you lost it before finishing setup, restart the backend (`docker compose --env-file .env -f infra/docker-compose.prod.yml restart backend`) and read it again; a token less than a minute old is kept, so wait a minute first.

## 4. Create the workspace, the Admin and the GitHub App

Open `https://<host>/setup`.

1. **Step 1:** enter the setup token, a workspace name and slug, your name, email and a password of at least 12 characters, then click **Create workspace**. You are now signed in as the first Admin.
2. **Step 2:** under "Who should own the App?" choose your personal account or an organization (with its login). Pick the account that **owns the repositories** you want to deploy: the App is private, so GitHub only lets you install it there. Click **Create GitHub App** and confirm on GitHub.

Expected: you come back to ReleaseGuard with "GitHub App `<name>` is ready." The App's credentials are stored encrypted in the database; there is no key file to copy.

## 5. Install the App

Click **Continue to Settings → GitHub**, then **Connect GitHub**. On GitHub, choose **Only select repositories** and pick the ones you want ReleaseGuard to deploy, because the App can write to every repository it's installed on. Then approve the authorization request. You can change the selection later in the App installation's settings on GitHub (**Repository access**).

Expected: Settings → GitHub shows the installation as connected. It can show pending for a short moment while the worker checks that you control the installation.

## 6. Check the status page

Open **Settings → System** (`https://<host>/settings/system`).

| Item | Expected on a real domain | If it isn't |
|---|---|---|
| Worker | Running | See [Troubleshooting](#troubleshooting) |
| Database migrations | Up to date | Run the update commands in [Operate](#operate) |
| GitHub App | Configured and reachable | "Configured, not checked yet" is normal for about 5 minutes. "GitHub unreachable": check that the server can make outbound HTTPS calls |
| Webhooks | Receiving deliveries | GitHub sends an `installation` event when you install the App. If it still says "No delivery yet", open the App's settings on GitHub, **Advanced → Recent deliveries**, open a delivery and click **Redeliver** |
| AI assistant | Off | Optional; see [Operate](#operate). Deployments never depend on it |

When nothing is red, the installation is ready.

## 7. Next

[Connect your repository](CONNECT_YOUR_REPOSITORY.md): add your application and its environments, and open the setup pull request.

## On localhost

`./setup.sh --domain localhost` works for a trial, with these differences:

- The certificate comes from Caddy's local authority, so your browser warns until you accept it.
- GitHub can't reach your computer. The App is created without a webhook, **Webhooks** stays "No delivery yet" (neutral, expected), and a periodic check (the reconcile sweep) still updates deployment status.
- A CI job on GitHub's hosted runners can't reach your computer either, so releases can't be registered from CI (`POST /api/v1/releases/ci`).

## Add a member

Setup creates one Admin and turns on the workspace setting `block_self_approval`: you can't approve your own deployment request (403 `self_approval_blocked`), for example to production. So add a second person.

1. As an Admin, open **Settings → Members** and click **Invite member**.
2. Enter their email and a role. To approve your requests they need **Reviewer** or **Admin**; the default, Developer, can request deployments but not approve them.
3. Copy the link and send it to them yourself (ReleaseGuard sends no email). **It is shown only once**, works once and lasts 7 days.
4. They open it, choose a name and a password, and sign in.

Inviting the same email again replaces the earlier link. A removed member who is invited back sets a new password and keeps their old name. You change a role or remove a member on the same page. The workspace always keeps at least one active Admin, so the last one can't be removed or given another role. Removing or demoting an Admin also cancels the open invites they created.

### A team of one

To approve your own requests instead, run this. **It removes the second pair of eyes on every approval in the workspace.** Set `HOST` to the domain you gave `setup.sh`; both calls send the `Origin` header, which must be exactly `https://<host>`. On `localhost`, add `-k` to both `curl` commands.

```bash
HOST=releaseguard.example.com
read -r -p "Admin email: " EMAIL
read -r -s -p "Password: " PASSWORD; echo
JAR=$(mktemp)
printf '{"email":"%s","password":"%s"}' "$EMAIL" "$PASSWORD" |
  curl -fsS -c "$JAR" -H "Origin: https://$HOST" -H "Content-Type: application/json" \
    --data-binary @- "https://$HOST/api/v1/auth/login" > /dev/null
curl -fsS -b "$JAR" -X PATCH -H "Origin: https://$HOST" -H "Content-Type: application/json" \
  -d '{"block_self_approval": false}' "https://$HOST/api/v1/workspace/settings"
rm -f "$JAR"; unset PASSWORD
```

Expected: the second command prints the settings with `"block_self_approval":false`. A password that contains `"` or `\` must be written as `\"` or `\\` when you type it. To turn the protection back on, run the same commands with `true`.

## Operate

In the commands below, `up -d` (not `restart`) is what makes a changed `.env` take effect.

### Logs

```bash
docker compose --env-file .env -f infra/docker-compose.prod.yml logs -f backend worker
```

### Update to a newer version

```bash
git pull
docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait proxy backend worker frontend
```

Database migrations run before the backend starts. Back up first.

### Backups and settings

**Back up the database,** then test the newest dump:

```bash
infra/scripts/backup.sh --local-only
infra/scripts/restore.sh "$(ls -t ~/backups/releaseguard/daily/rg-*.dump | head -n 1)"
```

Dumps go to `~/backups/releaseguard/daily/`, or to `/var/backups/releaseguard/daily/` when you run the script as root (use that path in the second command). To test another dump, pass its path: `infra/scripts/restore.sh <dump>`. It loads the dump into a scratch container, never touches the live database, and ends with `restore: ok`.

`--local-only` keeps the dump on the same server only. For an off-host copy, set `BACKUP_OFFHOST_DEST` (without it and without `--local-only`, `backup.sh` fails); see [infra/README.md](../infra/README.md#backups). Keep a copy of `.env` with your backups.

**Turn the AI assistant on:** set `AI_API_KEY` in `.env` (an Anthropic API key), then

```bash
docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --force-recreate backend worker
```

Expected: **Settings → System** shows AI assistant "On". This means a key is set; the page doesn't check that the key works.

**Rotate the encryption key:**

1. Make a new key:

   ```bash
   head -c 32 /dev/urandom | base64
   ```

2. In `.env`, move the current value of `SECRETS_ENCRYPTION_KEY` to `SECRETS_ENCRYPTION_KEY_PREVIOUS`. That line is commented out, so remove the leading `#` and the space after it. Then put the new key in `SECRETS_ENCRYPTION_KEY`.
3. Recreate `backend` and `worker`:

   ```bash
   docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --force-recreate backend worker
   ```

4. The backend re-encrypts the stored values as it starts. After about half a minute, check:

   ```bash
   docker compose --env-file .env -f infra/docker-compose.prod.yml logs backend | grep "instance_settings.rotated"
   ```

   Expected: a line with a `count` above 0 (the GitHub App's stored values: 6 on a real domain, 5 on localhost, where there is no webhook secret). If there is no line, don't remove the old key: check the backend logs first. Do this check before you recreate the containers again, which discards these logs.
5. Only then remove the `SECRETS_ENCRYPTION_KEY_PREVIOUS` line, or comment it out again, and repeat the command in step 3. **Settings → System** should still show the GitHub App as "Configured and reachable" (it can read "Configured, not checked yet" for about 5 minutes).

See [ADR-0009](adr/0009-encrypted-instance-settings-and-setup-token.md).

## Troubleshooting

| Problem | What to do |
|---|---|
| `.env already exists; refusing to overwrite it.` | A previous run wrote it. Retry with `docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait proxy backend worker frontend` |
| `port 80 or 443 is already in use` | Find the program with `sudo ss -ltnp '( sport = :80 or sport = :443 )'` and stop it, for example `sudo systemctl disable --now nginx` |
| `the stack didn't start` | Read the logs, fix the cause, then run the retry command above. Don't delete or replace `.env` while the database volume exists: its passwords and key belong to that data. A truly new install needs `down -v` first, **which deletes all data** |
| The browser rejects the certificate on a real domain | Check the DNS record and that ports 80 and 443 are reachable from the internet, then read `logs proxy` |
| Settings → System shows Worker "Not running" (it appears about a minute after the worker stops) | `docker compose --env-file .env -f infra/docker-compose.prod.yml up -d worker` |
