import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { apiAs, connectGitHub, signIn } from "./support";

// SCRUM-137: connect wizard -> setup pull request, against infra/e2e/fake_github.py.

/** An application whose repository is not in the listing, so the wizard shows the picker. */
async function createUnlinkedApp(admin: APIRequestContext, label: string): Promise<string> {
  const suffix = `${label}-${Date.now()}`;
  const response = await admin.post("/api/v1/applications", {
    data: {
      name: `E2E ${suffix}`,
      repository_owner: "octo-e2e",
      repository_name: `unlisted-${suffix}`,
      ci_workflow_path: ".github/workflows/ci.yml",
    },
  });
  expect(response.status()).toBe(201);
  return (await response.json()).id;
}

async function requestSetupPullRequest(page: Page, repository: string) {
  const admin = await apiAs("admin");
  await connectGitHub(admin);
  // The repository list is synced by its own worker job.
  await expect
    .poll(async () => (await admin.get("/api/v1/integrations/github/repositories")).text())
    .toContain(`octo-e2e/${repository}`);
  const applicationId = await createUnlinkedApp(admin, repository);

  await signIn(page, "admin");
  await page.goto(`/applications/${applicationId}/connect?step=repository`);
  await page.getByRole("button", { name: `octo-e2e/${repository}` }).click();
  await page.getByRole("button", { name: "Use this repository" }).click();
  await expect(page.getByText(`Linked to octo-e2e/${repository}`)).toBeVisible();

  await page.goto(`/applications/${applicationId}/connect?step=setup-pr`);
  await page.getByRole("button", { name: "Open setup pull request", exact: true }).click();
  return { admin, applicationId };
}

test("the wizard opens the setup pull request", async ({ page }) => {
  await requestSetupPullRequest(page, "wizard-ok");

  await expect(page.getByText("Pull request opened:")).toBeVisible();
  await expect(
    page.getByRole("link", { name: /^#\d+ \(opens GitHub in a new tab\)$/ }),
  ).toHaveAttribute("href", /^https:\/\/github\.com\/octo-e2e\/wizard-ok\/pull\/\d+$/);
});

test("a missing GitHub App permission is shown and no pull request is opened", async ({ page }) => {
  const { admin, applicationId } = await requestSetupPullRequest(page, "wizard-no-permission");

  await expect(page.getByRole("alert").filter({ hasText: "needs a permission" })).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Accept the new permissions on GitHub" }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Request again" })).toBeVisible();

  const setup = await admin.get(`/api/v1/applications/${applicationId}/setup-pr`);
  const body = await setup.json();
  expect(body).toMatchObject({ status: "needs_permission" });
  expect(JSON.stringify(body)).not.toContain("/pull/");
});

test("a viewer cannot use the connect wizard", async ({ page }) => {
  const applicationId = await createUnlinkedApp(await apiAs("admin"), "viewer");

  await signIn(page, "viewer");
  await page.goto(`/applications/${applicationId}/connect`);

  await expect(page.getByText("connect a repository")).toBeVisible();
  await expect(page.getByRole("button", { name: "Use this repository" })).toHaveCount(0);
});
