/**
 * Setup and GitHub's side of the E2E tests (SCRUM-103). Plain functions, no Playwright fixtures.
 * Everything here goes through the public API, as a browser, CI or GitHub would.
 */
import { createHmac, randomBytes, randomInt, randomUUID } from "node:crypto";

import {
  expect,
  request,
  type APIRequestContext,
  type APIResponse,
  type Page,
} from "@playwright/test";

import type { components } from "../types/api";

type Schemas = components["schemas"];

const WEB_URL = "http://localhost:3100";
const API_URL = "http://localhost:8100";
const PASSWORD = "releaseguard-dev";
// The installation and account of infra/e2e/fake_github.py.
const INSTALLATION_ID = 424242;
const ACCOUNT_LOGIN = "octo-e2e";

export type Role = "admin" | "developer" | "reviewer" | "viewer";

export type App = {
  id: string;
  name: string;
  repository: string;
  repositoryId: number;
  developmentId: string;
};

export async function signIn(page: Page, role: Role): Promise<void> {
  await page.context().clearCookies();
  // Wait for the scripts too: a form filled before hydration would submit natively.
  await page.goto("/login", { waitUntil: "networkidle" });
  await page.getByLabel("Email").fill(`${role}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard/);
}

/** An API client signed in as a seeded user, with the Origin every unsafe request needs. */
export async function apiAs(role: Role): Promise<APIRequestContext> {
  const headers = { Origin: WEB_URL };
  const anonymous = await request.newContext({ baseURL: API_URL, extraHTTPHeaders: headers });
  const response = await anonymous.post("/api/v1/auth/login", {
    data: { email: `${role}@example.com`, password: PASSWORD },
  });
  expect(response.status()).toBe(200);
  // Sent by hand: the session cookie is Secure and this stack is plain http.
  const cookie = response
    .headersArray()
    .find((h) => h.name.toLowerCase() === "set-cookie" && h.value.startsWith("rg_session="))
    ?.value.split(";")[0];
  expect(cookie).toBeTruthy();
  await anonymous.dispose();
  return request.newContext({
    baseURL: API_URL,
    extraHTTPHeaders: { ...headers, Cookie: cookie! },
  });
}

async function read<T>(response: APIResponse, status: number): Promise<T> {
  expect(response.status(), await response.text()).toBe(status);
  return (await response.json()) as T;
}

/** Link the fake's installation to the workspace, unless an earlier test already did. */
export async function connectGitHub(admin: APIRequestContext): Promise<void> {
  const isActive = async () => {
    const all = await read<Schemas["IntegrationOut"][]>(
      await admin.get("/api/v1/integrations"),
      200,
    );
    return all.some((i) => i.installation_id === INSTALLATION_ID && i.status === "active");
  };
  if (await isActive()) return;

  const start = await read<Schemas["GitHubInstallStartOut"]>(
    await admin.post("/api/v1/integrations/github/install-state"),
    201,
  );
  await read(
    await admin.post("/api/v1/integrations/github/callback", {
      data: {
        installation_id: INSTALLATION_ID,
        setup_action: "install",
        code: "e2e-oauth-code",
        state: new URL(start.url).searchParams.get("state"),
      },
    }),
    202,
  );
  // The worker checks the installation before it becomes active.
  await expect.poll(isActive, { timeout: 60_000 }).toBe(true);
}

/** A new application whose Development needs an approval (and its rollbacks don't). */
export async function createApp(admin: APIRequestContext): Promise<App> {
  const suffix = randomUUID().slice(0, 8);
  const repositoryId = randomInt(1, 2_000_000_000);
  const app = await read<Schemas["ApplicationOut"]>(
    await admin.post("/api/v1/applications", {
      data: {
        name: `E2E ${suffix}`,
        repository_owner: ACCOUNT_LOGIN,
        repository_name: `e2e-${suffix}`,
        repository_id: repositoryId,
        ci_workflow_path: ".github/workflows/ci.yml",
      },
    }),
    201,
  );
  const environments = await read<Schemas["EnvironmentOut"][]>(
    await admin.get(`/api/v1/applications/${app.id}/environments`),
    200,
  );
  const development = environments.find((e) => e.environment_type === "development")!;
  // Set before any release exists: the default deploys each new release by itself. No health
  // URL is set, so verification passes at once.
  await read(
    await admin.patch(`/api/v1/environments/${development.id}`, {
      data: {
        policy: {
          auto_deploy_on_release: false,
          requires_approval: true,
          rollback_requires_approval: false,
        },
      },
    }),
    200,
  );
  return {
    id: app.id,
    name: app.name,
    repository: `e2e-${suffix}`,
    repositoryId,
    developmentId: development.id,
  };
}

export async function registerRelease(
  developer: APIRequestContext,
  app: App,
  version: string,
): Promise<Schemas["ReleaseOut"]> {
  return read(
    await developer.post("/api/v1/releases", {
      data: {
        application_id: app.id,
        version,
        commit_sha: randomBytes(20).toString("hex"),
        image_repository: `ghcr.io/${ACCOUNT_LOGIN}/${app.repository}`,
        image_digest: `sha256:${randomBytes(32).toString("hex")}`,
      },
    }),
    201,
  );
}

export async function requestDeployment(
  developer: APIRequestContext,
  app: App,
  releaseId: string,
): Promise<Schemas["DeploymentOut"]> {
  return read(
    await developer.post("/api/v1/deployments", {
      data: { release_id: releaseId, environment_id: app.developmentId },
    }),
    202,
  );
}

export async function getDeployment(
  api: APIRequestContext,
  id: string,
): Promise<Schemas["DeploymentOut"]> {
  return read(await api.get(`/api/v1/deployments/${id}`), 200);
}

export async function waitForStatus(
  api: APIRequestContext,
  id: string,
  status: Schemas["DeploymentOut"]["status"],
): Promise<void> {
  await expect
    .poll(async () => (await getDeployment(api, id)).status, { timeout: 60_000 })
    .toBe(status);
}

/** GitHub's side of a deploy: once the worker has dispatched, report the run's conclusion. */
export async function finishRun(
  api: APIRequestContext,
  app: App,
  deploymentId: string,
  conclusion: "success" | "failure",
): Promise<void> {
  await expect
    .poll(async () => (await getDeployment(api, deploymentId)).workflow_run_id, { timeout: 60_000 })
    .not.toBeNull();
  const { workflow_run_id: runId } = await getDeployment(api, deploymentId);

  // The signature covers the exact bytes, so sign and send the same buffer.
  const body = Buffer.from(
    JSON.stringify({
      action: "completed",
      workflow_run: {
        id: runId,
        display_title: `deploy-${deploymentId}`,
        path: ".github/workflows/deploy.yml",
        status: "completed",
        conclusion,
        html_url: `https://github.com/${ACCOUNT_LOGIN}/${app.repository}/actions/runs/${runId}`,
      },
      repository: { id: app.repositoryId },
      installation: { id: INSTALLATION_ID },
    }),
  );
  const secret = process.env.E2E_WEBHOOK_SECRET;
  expect(secret, "run the tests through infra/e2e/run.sh").toBeTruthy();
  const github = await request.newContext({ baseURL: API_URL });
  const response = await github.post("/api/v1/github/webhooks", {
    headers: {
      "Content-Type": "application/json",
      "X-GitHub-Event": "workflow_run",
      "X-GitHub-Delivery": randomUUID(),
      "X-Hub-Signature-256": `sha256=${createHmac("sha256", secret!).update(body).digest("hex")}`,
    },
    data: body,
  });
  expect(response.status(), await response.text()).toBe(200);
  await github.dispose();
}
