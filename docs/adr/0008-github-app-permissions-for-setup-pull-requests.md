# 0008. GitHub App permissions for setup pull requests

- **Status:** Accepted
- **Date:** 2026-12-02
- **Jira:** SCRUM-117

## Context
"Connect repository" (Sprint 2) adds the files a repository needs to work with ReleaseGuard: a `deploy.yml` that follows the dispatch contract and a register job for `ci.yml` (SCRUM-118). Writing them means the GitHub App needs more than Actions RW, Contents R and Metadata R. The question is how little more, and whether the App also stores deploy keys and target secrets for the user.

## Decision
- Add **Contents: write**, **Pull requests: write** and **Workflows: write** (a file under `.github/workflows/` needs the last one). Nothing else: no Administration, no Secrets, no Environments. The subscribed events stay `workflow_run` only.
- **Least-privilege tokens.** Every installation token is minted with only the permissions its call needs: dispatch and reconcile get actions write + metadata read, listings get metadata read. Only the setup-PR job (SCRUM-119) mints a token with contents, pull_requests and workflows write, scoped with `repository_ids` to the one repository.
- Writes go **only through a pull request from the branch `releaseguard/setup`**. The App never pushes, updates a ref or writes a file on the default branch, and a setup branch equal to the default branch is refused. This is a rule enforced in code, not a property of the App or its tokens: `GitHubAppClient` will enforce it in SCRUM-119 and test it there. It is planned, not built yet.
- **Deploy keys and target secrets stay a manual step.** The wizard shows the steps; ReleaseGuard never stores or sets them.
- Until the manifest flow (SCRUM-130) includes these permissions, the development App is edited by hand ([GITHUB_APP_SETUP.md](../GITHUB_APP_SETUP.md#grant-the-setup-pull-request-permissions-by-hand-until-scrum-130)).
- **Failure path `needs_permission`:** GitHub asks the account owner to accept updated permissions, and until they do the installation token has the old ones. The setup-PR job treats a 403, or a `contents`, `pull_requests` or `workflows` write missing from the installation's permissions, as `needs_permission`: it marks the request with a link to the installation's settings page and writes nothing. Dispatch and webhooks keep working on the old permissions.

## Alternatives considered

| Option | Verdict |
|---|---|
| **Pull request only, deploy keys manual** (chosen) | A human merges every change; the blast radius is bounded |
| Also store deploy keys (Secrets and Environments write) | Rejected: the App could overwrite any secret in the repository. SCRUM-125 is dropped |
| Commit directly to the default branch | Rejected: no human review, and it bypasses branch protection intent |
| A personal access token | Rejected: broad, long-lived, tied to a person (security.md) |

## Consequences
- Easier: the user reviews exactly what is added; the setup is one reviewable PR.
- Harder: **a leaked App private key is now much worse.** An attacker can mint a full-permission token, push a changed `deploy.yml` (Workflows write) to the default branch, and dispatch it as the App bot, which is exactly the `triggering_actor` the template allows. That gets past the approval gate and exposes environment secrets. Before this ADR (Contents read only), a leak could only dispatch the existing, validated `deploy.yml`. The PR-only rule does not limit a stolen key. Mitigations, part of the setup contract (the wizard, SCRUM-121, and the docs, SCRUM-124, must state them):
  - (a) a default-branch ruleset that requires a reviewed PR, with no bypass for the App;
  - (b) a deployment-branch policy on every GitHub environment that allows only the default branch, so a run on `releaseguard/setup` or any other ref never gets environment secrets;
  - (c) key storage and rotation per [GITHUB_APP_SETUP.md § Rotation](../GITHUB_APP_SETUP.md#rotation-and-incidents).
- Existing installations must accept the new permissions before setup works; the `needs_permission` state tells them so.
- The manifest flow (SCRUM-130) must request these permissions.
