// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ReleaseDetails } from "@/components/releases/release-details";
import type { Environment } from "@/services/applications";
import type { Release } from "@/services/releases";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  useParams: () => ({ releaseId: RID }),
}));

afterEach(() => {
  cleanup();
  push.mockReset();
});

const RID = "11111111-1111-4111-8111-111111111111";
const DIGEST = `sha256:${"ab".repeat(32)}`;
const COMMIT = "0123456789abcdef0123456789abcdef01234567";

const RELEASE: Release = {
  id: RID,
  application_id: "a1",
  version: "1.4.0",
  commit_sha: COMMIT,
  branch: "main",
  image_repository: "ghcr.io/acme/taskflow",
  image_tag: "1.4.0",
  image_digest: DIGEST,
  source: "ci",
  workflow_run_id: 987,
  workflow_url: "https://github.com/acme/taskflow/actions/runs/987",
  created_by: null,
  release_notes: null,
  created_at: "2026-12-01T09:00:00Z",
};

function env(id: string, type: Environment["environment_type"], extra = {}): Environment {
  return {
    id,
    application_id: "a1",
    environment_type: type,
    health_url: null,
    expected_status: 200,
    check_interval_seconds: 60,
    timeout_ms: 5000,
    failure_threshold: 3,
    verify_successes: 3,
    verify_timeout_seconds: 300,
    health_status: "unknown",
    consecutive_failures: 0,
    current_deployment_id: null,
    last_checked_at: null,
    next_check_at: null,
    created_at: "2026-11-27T09:00:00Z",
    policy: {
      auto_deploy_on_release: false,
      requires_approval: false,
      min_approvals: 1,
      approval_ttl_hours: 24,
      require_comment: false,
      promote_from_environment_id: null,
      rollback_requires_approval: false,
    },
    ...extra,
  };
}

const ENVS = [
  env("e-stg", "staging"),
  env("e-prod", "production", {
    current_deployment_id: "d-cur",
    policy: {
      auto_deploy_on_release: false,
      requires_approval: true,
      min_approvals: 2,
      approval_ttl_hours: 24,
      require_comment: false,
      promote_from_environment_id: null,
      rollback_requires_approval: false,
    },
  }),
];

function deployment(id: string, environmentId: string, status: string, version: string) {
  return {
    id,
    application_id: "a1",
    application_name: "TaskFlow",
    release_id: RID,
    release_version: version,
    environment_id: environmentId,
    environment_type: environmentId === "e-prod" ? "production" : "staging",
    status,
    operation_type: "deploy",
    reason: null,
    requested_by: null,
    created_at: "2026-12-02T09:00:00Z",
    dispatched_at: null,
    finished_at: "2026-12-02T09:05:00Z",
    error_code: null,
    error_summary: null,
    workflow_run_id: null,
    workflow_url: null,
  };
}

const STAGING_OK = deployment("d-stg", "e-stg", "succeeded", "1.4.0");

function routes(role: "admin" | "developer" | "viewer" | "reviewer", extra = {}) {
  return {
    "GET /api/v1/auth/me": meReply(role),
    [`GET /api/v1/releases/${RID}`]: { status: 200, body: RELEASE },
    "GET /api/v1/applications/a1/environments": { status: 200, body: ENVS },
    "GET /api/v1/deployments": {
      status: 200,
      body: { items: [STAGING_OK], total: 1, page: 1, page_size: 20 },
    },
    "GET /api/v1/deployments/d-cur": {
      status: 200,
      body: deployment("d-cur", "e-prod", "succeeded", "1.3.0"),
    },
    ...extra,
  };
}

async function openDialog(role: "admin" | "developer" | "viewer" | "reviewer", extra = {}) {
  const fetchMock = stubApi(routes(role, extra));
  renderWithClient(<ReleaseDetails />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Request deployment" }));
  return { fetchMock, user };
}

describe("request deployment", () => {
  it.each(["viewer", "reviewer"] as const)("hides the button from a %s", async (role) => {
    stubApi(routes(role));
    renderWithClient(<ReleaseDetails />);
    await screen.findByRole("heading", { name: /Release 1.4.0/ });
    expect(screen.queryByRole("button", { name: "Request deployment" })).toBeNull();
  });

  it("shows commit, digest, current vs target and the staging result for production", async () => {
    const { user } = await openDialog("developer");
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain(COMMIT);
    expect(dialog.textContent).toContain(DIGEST);
    await screen.findByText("1.3.0");
    expect(dialog.textContent).toContain("Current version: 1.3.0 → target version: 1.4.0");
    expect(await screen.findByRole("link", { name: "View staging deployment" })).toBeTruthy();
    expect(dialog.textContent).toContain("Needs 2 approvals");
  });

  it("warns when staging has not succeeded", async () => {
    const { user } = await openDialog("developer", {
      "GET /api/v1/deployments": {
        status: 200,
        body: { items: [], total: 0, page: 1, page_size: 20 },
      },
    });
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    expect((await screen.findByRole("dialog")).textContent).toContain(
      "no succeeded staging deployment",
    );
  });

  it("posts the request with an Idempotency-Key and opens the deployment", async () => {
    const { fetchMock, user } = await openDialog("developer", {
      "POST /api/v1/deployments": {
        status: 201,
        body: deployment("d-new", "e-prod", "awaiting_approval", "1.4.0"),
      },
    });
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    await user.type(screen.getByLabelText("Reason (optional)"), "Ship it");
    const buttons = screen.getAllByRole("button", { name: "Request deployment" });
    await user.click(buttons[buttons.length - 1]);
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith("/deployments/d-new"));
    const [post] = requestsTo(fetchMock, "POST /api/v1/deployments");
    expect(await post.json()).toEqual({
      release_id: RID,
      environment_id: "e-prod",
      reason: "Ship it",
    });
    expect(post.headers.get("Idempotency-Key")).toBeTruthy();
  });

  it("keeps the dialog open and shows promotion_required", async () => {
    const { user } = await openDialog("developer", {
      "POST /api/v1/deployments": errorReply(422, "promotion_required", "Deploy to staging first."),
    });
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    const buttons = screen.getAllByRole("button", { name: "Request deployment" });
    await user.click(buttons[buttons.length - 1]);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Deploy to staging first.");
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(push).not.toHaveBeenCalled();
  });

  it("sends a new Idempotency-Key when the request changes after a refusal", async () => {
    const { fetchMock, user } = await openDialog("developer", {
      "POST /api/v1/deployments": errorReply(422, "promotion_required", "Deploy to staging first."),
    });
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    const submit = () => {
      const buttons = screen.getAllByRole("button", { name: "Request deployment" });
      return user.click(buttons[buttons.length - 1]);
    };
    await submit();
    await screen.findByRole("alert");
    await user.type(screen.getByLabelText("Reason (optional)"), "Hotfix");
    await submit();
    await vi.waitFor(() =>
      expect(requestsTo(fetchMock, "POST /api/v1/deployments")).toHaveLength(2),
    );
    const [first, second] = requestsTo(fetchMock, "POST /api/v1/deployments");
    expect(second.headers.get("Idempotency-Key")).not.toBe(first.headers.get("Idempotency-Key"));
  });

  it("links to the active deployment on environment_busy", async () => {
    const busy = deployment("d-busy", "e-prod", "deploying", "1.3.1");
    const { user } = await openDialog("admin", {
      "POST /api/v1/deployments": errorReply(409, "environment_busy", "Environment is busy."),
      "GET /api/v1/deployments": {
        status: 200,
        body: { items: [busy, STAGING_OK], total: 2, page: 1, page_size: 20 },
      },
    });
    await user.click(await screen.findByRole("radio", { name: "Production" }));
    const buttons = screen.getAllByRole("button", { name: "Request deployment" });
    await user.click(buttons[buttons.length - 1]);
    const link = await screen.findByRole("link", { name: /View the active deployment/ });
    expect(link.getAttribute("href")).toBe("/deployments/d-busy");
  });
});
