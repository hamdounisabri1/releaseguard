/** The demo journey (SCRUM-103): login, request, approve, status updates, rollback. */
import { expect, test, type Page } from "@playwright/test";

import {
  apiAs,
  connectGitHub,
  createApp,
  finishRun,
  getDeployment,
  registerRelease,
  requestDeployment,
  signIn,
  waitForStatus,
  type App,
} from "./support";

/** The status badge of the deployment page's title; "Succeeded" also appears elsewhere on it. */
const status = (page: Page) => page.locator('h1 [data-slot="badge"]');

/** The inbox card of an application's Development request. */
const approvalCard = (page: Page, app: App) =>
  page.locator('[data-slot="card"]').filter({
    has: page.getByRole("heading", { name: `${app.name} · Development` }),
  });

/** A new application with 1.0.0 running in Development and 2.0.0 registered. */
async function deployedApp() {
  const [admin, developer, reviewer] = await Promise.all([
    apiAs("admin"),
    apiAs("developer"),
    apiAs("reviewer"),
  ]);
  await connectGitHub(admin);
  const app = await createApp(admin);
  const v1 = await registerRelease(developer, app, "1.0.0");
  const v2 = await registerRelease(developer, app, "2.0.0");

  const first = await requestDeployment(developer, app, v1.id);
  const approved = await reviewer.post(`/api/v1/deployments/${first.id}/decisions`, {
    data: { decision: "approve" },
  });
  expect(approved.status(), await approved.text()).toBe(201);
  await finishRun(developer, app, first.id, "success");
  await waitForStatus(developer, first.id, "succeeded");
  return { app, developer, v1, v2 };
}

test("request, approve, deploy and roll back", async ({ page }) => {
  const { app, developer, v1, v2 } = await deployedApp();

  await signIn(page, "developer");
  await page.goto(`/releases/${v2.id}`);
  await page.getByRole("button", { name: "Request deployment" }).click();
  const request = page.getByRole("dialog");
  await request.getByRole("radio", { name: /Development/ }).check();
  await request.getByRole("button", { name: "Request deployment" }).click();
  await expect(page).toHaveURL(/\/deployments\/[0-9a-f-]{36}$/);
  const deploymentId = page.url().split("/").pop()!;
  await expect(status(page)).toContainText("Awaiting approval");

  await signIn(page, "reviewer");
  await page.goto("/approvals");
  await approvalCard(page, app).getByRole("button", { name: "Approve" }).click();
  await waitForStatus(developer, deploymentId, "deploying");

  await page.goto(`/deployments/${deploymentId}`);
  await expect(status(page)).toContainText("Deploying");
  await finishRun(developer, app, deploymentId, "success");
  // No reload: the page polls while the deployment is active.
  await expect(status(page)).toContainText("Succeeded");

  await signIn(page, "developer");
  await page.goto(`/applications/${app.id}`);
  await page.getByRole("button", { name: "Roll back Development" }).click();
  const rollback = page.getByRole("dialog");
  await rollback.getByRole("radio", { name: /1\.0\.0/ }).check();
  await rollback.getByLabel("Reason (required)").fill("E2E: 2.0.0 misbehaves");
  await rollback.getByRole("checkbox").check();
  await rollback.getByRole("button", { name: "Confirm rollback" }).click();
  await expect(page).toHaveURL(/\/deployments\/[0-9a-f-]{36}$/);
  const rollbackId = page.url().split("/").pop()!;
  await expect(page.getByText("Rollback of")).toBeVisible();
  await expect(status(page)).toContainText("Deploying");
  await finishRun(developer, app, rollbackId, "success");
  await expect(status(page)).toContainText("Succeeded");

  expect(await getDeployment(developer, rollbackId)).toMatchObject({
    status: "succeeded",
    release_id: v1.id,
    rollback_of_deployment_id: deploymentId,
  });
});

test("a Viewer can't act, and a rejected request deploys nothing", async ({ page }) => {
  const { app, developer, v2 } = await deployedApp();
  const pending = await requestDeployment(developer, app, v2.id);

  // Each "button absent" check waits for its page's content first.
  await signIn(page, "viewer");
  await page.goto(`/releases/${v2.id}`);
  await expect(page.getByText(v2.image_digest).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Request deployment" })).toHaveCount(0);
  await page.goto("/approvals");
  const card = approvalCard(page, app);
  await expect(card).toBeVisible();
  await expect(card.getByRole("button", { name: "Approve" })).toHaveCount(0);
  await expect(card.getByRole("button", { name: "Reject" })).toHaveCount(0);
  await page.goto(`/applications/${app.id}`);
  await expect(page.getByRole("link", { name: "1.0.0" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Roll back Development" })).toHaveCount(0);

  const viewer = await apiAs("viewer");
  const refused = await viewer.post(`/api/v1/deployments/${pending.id}/decisions`, {
    data: { decision: "approve" },
  });
  expect(refused.status()).toBe(403);
  expect(await refused.json()).toMatchObject({ error: { code: "forbidden" } });

  await signIn(page, "reviewer");
  await page.goto("/approvals");
  await approvalCard(page, app).getByLabel("Comment").fill("E2E: not this one");
  await approvalCard(page, app).getByRole("button", { name: "Reject" }).click();
  await waitForStatus(developer, pending.id, "rejected");

  await page.goto(`/deployments/${pending.id}`);
  await expect(status(page)).toContainText("Rejected");
  expect((await getDeployment(developer, pending.id)).workflow_run_id).toBeNull();
});
