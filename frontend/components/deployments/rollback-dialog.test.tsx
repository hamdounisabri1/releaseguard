// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentsTab } from "@/components/environments/environments-tab";
import type { Environment } from "@/services/applications";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
}));

afterEach(() => {
  cleanup();
  push.mockReset();
});

const DIGEST_CUR = `sha256:${"cd".repeat(32)}`;
const DIGEST_OLD = `sha256:${"ab".repeat(32)}`;
const OLD_RELEASE = "22222222-2222-4222-8222-222222222222";

const PROD: Environment = {
  id: "e-prod",
  application_id: "a1",
  environment_type: "production",
  health_url: null,
  expected_status: 200,
  check_interval_seconds: 60,
  timeout_ms: 5000,
  failure_threshold: 3,
  verify_successes: 3,
  verify_timeout_seconds: 300,
  health_status: "healthy",
  consecutive_failures: 0,
  current_deployment_id: "d-cur",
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
};

const CANDIDATES = {
  environment_id: "e-prod",
  current: {
    deployment_id: "d-cur",
    release_id: "33333333-3333-4333-8333-333333333333",
    version: "1.4.0",
    image_digest: DIGEST_CUR,
    status: "succeeded",
  },
  items: [
    {
      deployment_id: "d-old",
      release_id: OLD_RELEASE,
      version: "1.3.0",
      image_digest: DIGEST_OLD,
      commit_sha: "0123456789abcdef0123456789abcdef01234567",
      last_succeeded_at: "2026-12-01T09:00:00Z",
    },
  ],
};

function routes(role: "admin" | "developer" | "viewer", extra = {}) {
  return {
    "GET /api/v1/auth/me": meReply(role),
    "GET /api/v1/applications/a1/environments": { status: 200, body: [PROD] },
    "GET /api/v1/environments/e-prod/health-checks": { status: 200, body: [] },
    "GET /api/v1/deployments/d-cur": {
      status: 200,
      body: { id: "d-cur", release_version: "1.4.0" },
    },
    "GET /api/v1/environments/e-prod/rollback-candidates": { status: 200, body: CANDIDATES },
    ...extra,
  };
}

async function openDialog(role: "admin" | "developer" | "viewer", extra = {}) {
  const fetchMock = stubApi(routes(role, extra));
  renderWithClient(<EnvironmentsTab applicationId="a1" />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Roll back Production" }));
  return { fetchMock, user };
}

async function fillAndConfirm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("radio"));
  await user.type(screen.getByLabelText("Reason (required)"), "  Bad release  ");
  await user.click(screen.getByRole("checkbox"));
  await user.click(screen.getByRole("button", { name: "Confirm rollback" }));
}

describe("rollback dialog", () => {
  it("hides the button from a viewer", async () => {
    stubApi(routes("viewer"));
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    await screen.findByRole("heading", { name: /Production/ });
    expect(screen.queryByRole("button", { name: "Roll back Production" })).toBeNull();
  });

  it("shows current vs target and keeps confirm disabled until reason and checkbox", async () => {
    const { user } = await openDialog("developer");
    const dialog = await screen.findByRole("dialog");
    await screen.findByRole("radio");
    expect(dialog.textContent).toContain("1.4.0");
    expect(dialog.textContent).toContain(DIGEST_CUR);
    expect(dialog.textContent).toContain("1.3.0");
    const confirm = screen.getByRole("button", { name: "Confirm rollback" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByRole("radio"));
    await user.type(screen.getByLabelText("Reason (required)"), "Bad release");
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByRole("checkbox"));
    expect((confirm as HTMLButtonElement).disabled).toBe(false);
    expect(dialog.textContent).toContain("Roll Production back from 1.4.0 to 1.3.0");
  });

  it("posts the exact body and opens the new deployment", async () => {
    const { fetchMock, user } = await openDialog("developer", {
      "POST /api/v1/rollbacks": { status: 202, body: { id: "d-new" } },
    });
    await fillAndConfirm(user);
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith("/deployments/d-new"));
    const [post] = requestsTo(fetchMock, "POST /api/v1/rollbacks");
    expect(await post.json()).toEqual({
      environment_id: "e-prod",
      release_id: OLD_RELEASE,
      reason: "Bad release",
    });
  });

  it("explains when no earlier release succeeded and keeps confirm disabled", async () => {
    await openDialog("developer", {
      "GET /api/v1/environments/e-prod/rollback-candidates": {
        status: 200,
        body: { ...CANDIDATES, items: [] },
      },
    });
    const dialog = await screen.findByRole("dialog");
    await vi.waitFor(() =>
      expect(dialog.textContent).toContain("No earlier release succeeded in this environment"),
    );
    expect(screen.queryByRole("button", { name: "Confirm rollback" })).not.toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(
      (screen.getByRole("button", { name: "Confirm rollback" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("shows environment_busy with a link to the active deployment", async () => {
    const busy = { id: "d-busy", release_version: "1.4.1", status: "deploying" };
    const { user } = await openDialog("admin", {
      "POST /api/v1/rollbacks": errorReply(409, "environment_busy", "Environment is busy."),
      "GET /api/v1/deployments": {
        status: 200,
        body: { items: [busy], total: 1, page: 1, page_size: 20 },
      },
    });
    await fillAndConfirm(user);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Environment is busy.");
    const link = await screen.findByRole("link", { name: /View the active deployment/ });
    expect(link.getAttribute("href")).toBe("/deployments/d-busy");
    expect(push).not.toHaveBeenCalled();
  });

  it("hides the button for an archived application", async () => {
    const fetchMock = stubApi(routes("admin"));
    renderWithClient(<EnvironmentsTab applicationId="a1" archived />);
    await screen.findByRole("heading", { name: /Production/ });
    await vi.waitFor(() => expect(requestsTo(fetchMock, "GET /api/v1/auth/me")).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByRole("button", { name: "Roll back Production" })).toBeNull();
  });

  it("keeps the dialog open on Escape while the rollback request is pending", async () => {
    const { user } = await openDialog("developer", {
      "POST /api/v1/rollbacks": () => new Promise<never>(() => {}),
    });
    await fillAndConfirm(user);
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("shows a 403 as an alert and keeps the dialog open", async () => {
    const { user } = await openDialog("developer", {
      "POST /api/v1/rollbacks": errorReply(403, "forbidden", "No."),
    });
    await fillAndConfirm(user);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("doesn't allow rolling back");
    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});
