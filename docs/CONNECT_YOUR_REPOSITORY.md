# Connect your repository

What ReleaseGuard needs from a repository before it can approve, dispatch and roll back deployments for it. The setup pull request adds most of this for you. This page is the contract, so you can review that pull request or do the same by hand.

**The examples are not copied here.** ReleaseGuard renders them from the templates in [`backend/app/templates/setup/`](../backend/app/templates/setup/), and the output for a sample repository is pinned by [`test_setup_templates.py`](../backend/tests/test_setup_templates.py). Read the pinned files:

| What | Template | Rendered example (tested) |
|---|---|---|
| `deploy.yml`, deploying over SSH to a Docker Compose host | [`deploy_ssh_compose.yml.tmpl`](../backend/app/templates/setup/deploy_ssh_compose.yml.tmpl) | [`deploy_ssh_compose.yml`](../backend/tests/golden/setup/deploy_ssh_compose.yml) |
| `deploy.yml`, with your own deploy step | [`deploy_custom.yml.tmpl`](../backend/app/templates/setup/deploy_custom.yml.tmpl) | [`deploy_custom.yml`](../backend/tests/golden/setup/deploy_custom.yml) |
| The `register` job for your CI workflow | [`register_job.yml.tmpl`](../backend/app/templates/setup/register_job.yml.tmpl) | [`register_job.yml`](../backend/tests/golden/setup/register_job.yml) |

A working example is the sample app [**TaskFlow**](https://github.com/hamdounisabri1/taskflow): its `ci.yml` registers each release and its `deploy.yml` is what ReleaseGuard dispatches.

## What Connect does

1. **Install the GitHub App** (Settings, GitHub, **Connect GitHub**). The link becomes active only after the worker proves you control the installation ([GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md), [`security.md`](../.claude/rules/security.md#github-and-webhooks)). Choose the repositories on GitHub, never "All repositories".
2. **Pick the repository** from the synced list when you create the application, or later in the wizard (the application's **Connect repository** button). The wizard also walks through the environments, the deploy method and the setup pull request, and lists the manual steps with copy buttons (bash and PowerShell).
3. **Request the setup pull request** (Admin or Developer). The worker opens one pull request from the `releaseguard/setup` branch, using a token limited to that repository. It never writes to the default branch ([ADR-0008](adr/0008-github-app-permissions-for-setup-pull-requests.md)). Asking again updates the same pull request: each request **force-updates `releaseguard/setup` from the default branch**, so commits you push to that branch are replaced. To change `deploy.yml`, merge the pull request first and edit it on the default branch.
4. **If the App lacks the new permissions**, the request ends `needs_permission` and nothing is written. Accept them on GitHub (installation settings, **Review request**; steps in [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md#grant-the-setup-pull-request-permissions-by-hand-until-scrum-130)) and request again.
5. **You review and merge it.** ReleaseGuard never merges.

The pull request adds `.github/workflows/deploy.yml`. Its body also holds the `register` job to paste under `jobs:` in your CI workflow, because ReleaseGuard cannot edit your CI file for you. The rendered `deploy.yml` and `register` job already carry ReleaseGuard's URL, the OIDC audience and the App's bot login, so the body lists only what you must still do:

- for the SSH method, the environment variables `DEPLOY_HOST` and `DEPLOY_USER` and the secrets `DEPLOY_SSH_KEY` and `DEPLOY_KNOWN_HOSTS`; for the custom method, replacing the marked step (until then every run fails on purpose);
- the branch ruleset and environment policy below.

## The connection checklist

`GET /applications/{id}/connection` tells you how far an application is from connected, from data ReleaseGuard already has (it never calls GitHub). Each item is `done`, `pending` or `failed`, and a pending or failed one carries a `fix_hint` and a link to the step below:

| Item | Done when | Fix, if not |
|---|---|---|
| `github_app` | The integration is `active`. `failed` when it was disconnected or GitHub no longer knows the installation | [1. App installed](#1-app-installed) |
| `repository_listed` | The repository is in the synced list (matched by its GitHub id once the application has one, so a rename doesn't hide it; else by owner and name). `failed` when the App is connected but doesn't list it | [1. App installed](#1-app-installed): grant the App access to the repository, then refresh the list |
| `repository_id` | The application has its GitHub repository id | Pick the repository from the list when editing the application ([2](#2-ci-registers-every-release) binds CI tokens to it) |
| `setup_pull_request` | The setup pull request is **merged**, or a deployment of the application already `succeeded` (a repository set up by hand has `deploy.yml` on its default branch). `pending` while it is being opened or still open; `failed` when it was closed without merging (request it again: a pull request reopened on GitHub isn't checked again), needs a permission, or couldn't be opened. The worker re-reads its state every 5 minutes | [What Connect does](#what-connect-does) |
| `first_release` | Any release was registered | [2. CI registers every release](#2-ci-registers-every-release) |
| `first_deployment` | Any deployment `succeeded`. A failed latest one is `failed`: `dispatch_failed` or `run_not_found` points to [3. `deploy.yml`](#3-deployyml), `run_failed` to [3](#3-deployyml) and [Manual steps](#manual-steps-releaseguard-never-does) | [3. `deploy.yml`](#3-deployyml) |

After these six come one `health_url` item per environment (`environment_id`, `environment_type`), from that environment's newest **test** (`kind='test'`) check: `pending` while no URL is saved or it hasn't been tested, `done` after a passing test, `failed` (with the reason code) after a failed or blocked one. Fix: [5. Health URLs](#health-url).

## The contract

### 1. App installed
The App is installed on the repository's own account and the integration is `active`. Dispatch goes only to a repository of that account.

### 2. CI registers every release
The `register` job runs after the job that builds and pushes the image:

- it needs `permissions: id-token: write` and nothing else;
- it sends a **GitHub OIDC token** (audience = the server's `GITHUB_OIDC_AUDIENCE`) to `POST /api/v1/releases/ci`; no shared secret exists;
- it runs only on a push to the default branch or a tag;
- the body carries the version, commit SHA, image repository, `image_digest` and `workflow_run_id`; ReleaseGuard checks them against the token's repository id, workflow, SHA and run id, and accepts **one release per CI run**;
- the digest is the registry's `sha256:<64 hex>` output of your image job, never a tag.

### 3. `deploy.yml`
- Triggered by `workflow_dispatch` only, with exactly four inputs: `release_id`, `image_digest`, `environment`, `deployment_id`.
- `run-name: deploy-${{ inputs.deployment_id }}`. ReleaseGuard matches workflow events to a deployment by this name.
- Inputs are validated (UUIDs, `^sha256:[0-9a-f]{64}$`, a configured environment) before use and reach the shell only through `env:`.
- The image is pulled and checked **by digest**, never by a mutable tag. A rollback is the same workflow with an earlier digest.
- **Actor check:** the run is refused unless `github.triggering_actor` is the App's bot login, so nobody can start a deploy by hand.
- **Default branch only:** the run is refused on any other ref.
- **Age limit:** a run created more than 30 minutes ago is refused, because ReleaseGuard may have given up on it.
- No `concurrency` group: GitHub would cancel a queued run that ReleaseGuard dispatched. ReleaseGuard itself allows one active deployment per environment.

### 4. Environments
Create the GitHub environments `development`, `staging` and `production` (the ones you configured in ReleaseGuard), and by hand:

- a **deployment-branch policy** allowing only the default branch, so no other ref gets the environment's secrets;
- **Allow administrators to bypass** turned off on `production`;
- **no required reviewers**: ReleaseGuard is the approval gate, and waiting for a reviewer counts against the 30-minute age limit;
- the deploy variables and secrets per environment.

<a id="health-url"></a>

### 5. Health URLs
Each environment may have a health URL that ReleaseGuard checks after a deploy. It must be `http` or `https`, and it is checked against an SSRF guard that refuses private, loopback and link-local addresses and redirects, on save and before every request.

An Admin sets it under **Configure** on the environment, then saves and presses **Test** (also in the Connect wizard's Environments step). The test runs in the worker, never changes the environment's health, and shows `Passed`, `Failed` or `Blocked` with a reason (for example `address_not_allowed`, `unresolvable`, `timeout`, `connection_error`, `redirect_refused`, `unexpected_status`). A blocked or failed test shows on the checklist until a later test passes.

## Manual steps ReleaseGuard never does
These follow [ADR-0008](adr/0008-github-app-permissions-for-setup-pull-requests.md):

- deploy keys and target secrets are yours to create and rotate;
- (a) a default-branch ruleset requiring a reviewed pull request, with no bypass for the App;
- (b) the deployment-branch policy on every environment, so `releaseguard/setup` or any other ref never gets environment secrets;
- (c) storing and rotating the App's private key ([GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md#rotation-and-incidents)).
