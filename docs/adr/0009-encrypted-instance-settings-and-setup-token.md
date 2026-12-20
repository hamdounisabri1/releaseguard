# 0009. Encrypted instance settings and the one-time setup token

- **Status:** Accepted
- **Date:** 2026-12-18
- **Jira:** SCRUM-127

## Context
Self-hosting should not mean hand-editing `.env` or registering the GitHub App by hand. The manifest flow (SCRUM-130) creates the App and returns its credentials, and the first-run wizard (SCRUM-133) creates the first workspace and Admin. Both need somewhere to keep instance-level secrets, and a way to stop a stranger from running the wizard on a fresh, internet-reachable instance.

## Decision
**Instance settings**
- A new **instance-level** table `instance_settings` (not a tenant table: no `workspace_id`; the repository is listed in `UNSCOPED_REPOSITORIES`). One row per name: GitHub App id, slug, client id, client secret, private key, webhook secret, and the AI key.
- Values are encrypted with **AES-256-GCM**. Each write uses a fresh random 12-byte nonce. The AAD is the setting name, so a ciphertext copied under another name fails to decrypt.
- One key, `SECRETS_ENCRYPTION_KEY`, from the environment: 32 random bytes in base64 (`openssl rand -base64 32`). It is optional, so dev and CI start unchanged; without it nothing can be stored.
- **Env wins.** A value set in the environment overrides the stored one; the store only fills what the environment leaves unset. One exception (SCRUM-143 review): a GitHub App whose id comes from the store takes all of its fields from the store, so env leftovers of another App never mix with it.
- **Rotation.** Each row stores a `key_id` (the first 8 bytes of the key's SHA-256, as hex). Procedure: set the new key as `SECRETS_ENCRYPTION_KEY`, move the old one to `SECRETS_ENCRYPTION_KEY_PREVIOUS`, restart, and remove PREVIOUS once the API's startup has re-encrypted the rows. PREVIOUS is used for decryption only.
- **The API never returns these values**, and logs, errors and audit entries never contain them.
- **A lost key means the stored secrets are unrecoverable**: enter them again (re-run the manifest flow or edit the settings). With rows stored, a missing or wrong key **stops API and worker startup** with a fixed message that names only the row count, never a value or exception text. A database that is unreachable or not migrated yet only skips the startup check (the API still starts and `/readyz` reports it); every later read of the stored settings decrypts each row, so a wrong key still fails at the point of use. Any other database error at startup stops it with the driver class and SQLSTATE only.

**Setup token**
- While **no workspace exists**, the API generates a token (`secrets.token_urlsafe(32)`) on **every start**, stores only its SHA-256 in the single-row table `setup_tokens`, and prints it once. An unused token issued less than a minute earlier is kept instead (several API processes starting together, or a quick restart): that start prints a line pointing at the earlier banner, never a second token, so the banner a user copies is never stale.
- `POST /setup` uses it up with one atomic `UPDATE … WHERE used_at IS NULL RETURNING` **before creating anything**. A wrong, missing or reused token returns 403 `invalid_setup_token`; failures are throttled like login (key `setup`), and a restart invalidates the earlier token.
- Once a workspace exists, every setup route returns **404**. A lost race (slug or email conflict) also returns 404.
- **The one sanctioned exception to "logs never contain tokens":** a single banner line on stderr (`print`, never structlog, whose `token` key is redacted). A structlog warning says a token was issued, without the value.
- A successful setup logs the new Admin in (sets the session cookie), so the wizard continues straight to the GitHub App step.

## Alternatives considered

| Option | Verdict |
|---|---|
| **AES-256-GCM in Postgres, one env key** (chosen) | No new service; the key stays out of backups of the database |
| Env file only | Rejected: the manifest flow can't write it, and the user would hand-edit credentials |
| A KMS or Vault | Rejected for v1: another service to run for a small team |
| Fernet | Rejected: no AAD, so rows could be swapped; AES-GCM with the name as AAD is as simple |
| A key per row | Rejected: more to lose and to rotate, with no gain over one key |
| No setup token (first visitor wins) | Rejected: a stranger could claim a fresh instance |

## Consequences
- Easier: a self-hoster needs one extra secret, not a pile of App credentials in `.env`.
- Harder: losing `SECRETS_ENCRYPTION_KEY` loses the stored secrets; back it up with the env file. A database dump alone can't read them, but a dump plus the key can.
- The setup token is visible in the container logs on a fresh instance; anyone who can read them can set up the instance, which is the same trust as owning the host.
- `security.md` is updated: App credentials and the AI key may live encrypted in Postgres, and only the setup token banner may print a secret.
