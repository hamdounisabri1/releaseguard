// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentSettings } from "@/components/environments/environment-settings";
import type { Environment } from "@/services/applications";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => params,
}));

afterEach(() => {
  cleanup();
  params = {};
});

const PROD: Environment = {
  id: "e-prod",
  application_id: "a1",
  environment_type: "production",
  health_url: "https://taskflow.example/healthz",
  expected_status: 200,
  check_interval_seconds: 60,
  timeout_ms: 5000,
  failure_threshold: 3,
  verify_successes: 3,
  verify_timeout_seconds: 300,
  health_status: "healthy",
  consecutive_failures: 0,
  current_deployment_id: null,
  last_checked_at: null,
  next_check_at: null,
  created_at: "2026-11-27T09:00:00Z",
  policy: {
    auto_deploy_on_release: false,
    requires_approval: true,
    min_approvals: 1,
    approval_ttl_hours: 24,
    require_comment: false,
    promote_from_environment_id: null,
    rollback_requires_approval: false,
  },
};
const STAGING: Environment = { ...PROD, id: "e-stg", environment_type: "staging" };

const APP = {
  id: "a1",
  name: "TaskFlow",
  description: "",
  repository_owner: "acme",
  repository_name: "taskflow",
  repository_id: 42,
  default_branch: "main",
  ci_workflow_path: ".github/workflows/ci.yml",
  deploy_workflow_path: ".github/workflows/deploy.yml",
  status: "active",
  archived_at: null,
  created_at: "2026-11-27T09:00:00Z",
  updated_at: "2026-11-27T09:00:00Z",
};

function routes(role: "admin" | "developer" | "viewer", overrides = {}) {
  return {
    "GET /api/v1/auth/me": meReply(role),
    "GET /api/v1/applications/a1": { status: 200, body: APP },
    "GET /api/v1/applications/a1/environments": { status: 200, body: [STAGING, PROD] },
    "GET /api/v1/environments/e-prod": { status: 200, body: PROD },
    ...overrides,
  };
}

async function replaceValue(label: string, value: string) {
  const user = userEvent.setup();
  const input = screen.getByLabelText(label);
  await user.clear(input);
  if (value) await user.type(input, value);
  return user;
}

describe("EnvironmentPolicyForm", () => {
  it("loads the policy, saves only the changes and keeps the saved values", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    let current = PROD;
    const fetchMock = stubApi(
      routes("admin", {
        "GET /api/v1/environments/e-prod": () => ({ status: 200, body: current }),
        "PATCH /api/v1/environments/e-prod": async (request: Request) => {
          const { policy } = await request.json();
          current = { ...current, policy: { ...current.policy, ...policy } };
          return { status: 200, body: current };
        },
      }),
    );
    const view = renderWithClient(<EnvironmentSettings />);

    const approvals = (await screen.findByLabelText("Approvals needed")) as HTMLInputElement;
    expect(approvals.value).toBe("1");
    expect(
      screen.getByRole("switch", { name: /Require approval$/ }).getAttribute("aria-checked"),
    ).toBe("true");

    const user = await replaceValue("Approvals needed", "2");
    await user.selectOptions(screen.getByLabelText("Promote from"), "e-stg");
    await user.click(screen.getByRole("switch", { name: /Require a comment/ }));
    await user.click(screen.getByRole("button", { name: "Save policy" }));

    expect(await screen.findByText("Policy saved.")).toBeTruthy();
    const [patch] = requestsTo(fetchMock, "PATCH /api/v1/environments/e-prod");
    expect(await patch.json()).toEqual({
      policy: { min_approvals: 2, promote_from_environment_id: "e-stg", require_comment: true },
    });

    // A fresh visit shows the saved values.
    view.unmount();
    renderWithClient(<EnvironmentSettings />);
    expect(((await screen.findByLabelText("Approvals needed")) as HTMLInputElement).value).toBe(
      "2",
    );
    expect((screen.getByLabelText("Promote from") as HTMLSelectElement).value).toBe("e-stg");
  });

  it("shows the saved promote-from environment when the environments load last", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    stubApi(
      routes("admin", {
        "GET /api/v1/environments/e-prod": {
          status: 200,
          body: { ...PROD, policy: { ...PROD.policy, promote_from_environment_id: "e-stg" } },
        },
        "GET /api/v1/applications/a1/environments": async () => {
          await new Promise((resolve) => setTimeout(resolve, 50));
          return { status: 200, body: [STAGING, PROD] };
        },
      }),
    );
    renderWithClient(<EnvironmentSettings />);
    const select = (await screen.findByLabelText("Promote from")) as HTMLSelectElement;
    expect(select.value).toBe("e-stg");
  });

  it("checks the bounds before sending", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    const fetchMock = stubApi(routes("admin"));
    renderWithClient(<EnvironmentSettings />);
    await screen.findByLabelText("Approvals needed");

    const user = await replaceValue("Approvals needed", "9");
    await user.click(screen.getByRole("button", { name: "Save policy" }));

    expect(await screen.findByText("Use 5 or less.")).toBeTruthy();
    expect(requestsTo(fetchMock, "PATCH /api/v1/environments/e-prod")).toHaveLength(0);
  });

  it("shows a server validation error (422) next to the field", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    stubApi(
      routes("admin", {
        "PATCH /api/v1/environments/e-prod": errorReply(422, "validation_error", "Invalid.", {
          errors: [
            { loc: ["body", "policy", "approval_ttl_hours"], msg: "Too long to wait.", type: "x" },
          ],
        }),
      }),
    );
    renderWithClient(<EnvironmentSettings />);
    await screen.findByLabelText("Approvals needed");

    const user = await replaceValue("Request expires after (hours)", "48");
    await user.click(screen.getByRole("button", { name: "Save policy" }));

    expect(await screen.findByText("Too long to wait.")).toBeTruthy();
    expect(
      screen.getByLabelText("Request expires after (hours)").getAttribute("aria-invalid"),
    ).toBe("true");
  });

  it("shows invalid_policy on the promote-from field", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    stubApi(
      routes("admin", {
        "PATCH /api/v1/environments/e-prod": errorReply(
          422,
          "invalid_policy",
          "Promotion would create a cycle.",
        ),
      }),
    );
    renderWithClient(<EnvironmentSettings />);
    await screen.findByLabelText("Approvals needed");

    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Promote from"), "e-stg");
    await user.click(screen.getByRole("button", { name: "Save policy" }));

    expect(await screen.findByText("Promotion would create a cycle.")).toBeTruthy();
    expect(screen.getByLabelText("Promote from").getAttribute("aria-invalid")).toBe("true");
  });

  it.each(["developer", "viewer"] as const)(
    "gives a %s the permission-denied state and loads no environment",
    async (role) => {
      params = { applicationId: "a1", environmentId: "e-prod" };
      const fetchMock = stubApi(routes(role));
      renderWithClient(<EnvironmentSettings />);

      expect(await screen.findByText("You don't have access")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Save policy" })).toBeNull();
      expect(requestsTo(fetchMock, "GET /api/v1/environments/e-prod")).toHaveLength(0);
      expect(requestsTo(fetchMock, "GET /api/v1/applications/a1/environments")).toHaveLength(0);
    },
  );

  it("switches to the permission-denied state when the backend refuses the save (403)", async () => {
    params = { applicationId: "a1", environmentId: "e-prod" };
    stubApi(routes("admin", { "PATCH /api/v1/environments/e-prod": errorReply(403, "forbidden") }));
    renderWithClient(<EnvironmentSettings />);
    await screen.findByLabelText("Approvals needed");

    const user = await replaceValue("Approvals needed", "3");
    await user.click(screen.getByRole("button", { name: "Save policy" }));
    expect(await screen.findByText("You don't have access")).toBeTruthy();
  });
});
