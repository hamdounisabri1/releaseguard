// @vitest-environment jsdom
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentSettings } from "@/components/environments/environment-settings";
import { HealthTest } from "@/components/environments/health-test";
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

const GET = "GET /api/v1/environments/e1/health/test";
const POST = "POST /api/v1/environments/e1/health/test";
const REQUESTED = "2026-12-11T10:00:00Z";

function result(overrides = {}) {
  return {
    outcome: "pass",
    http_status: 200,
    response_time_ms: 42,
    error: null,
    checked_at: "2026-12-11T10:00:05Z",
    ...overrides,
  };
}

describe("HealthTest", () => {
  it("queues a test, polls until the result is newer than the request and shows it", async () => {
    let finished = false;
    const fetchMock = stubApi({
      [GET]: () => ({ status: 200, body: finished ? result() : null }),
      [POST]: () => {
        finished = true;
        return { status: 202, body: { queued: true, requested_at: REQUESTED } };
      },
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Test" }));
    const line = await screen.findByTestId("health-test-result", {}, { timeout: 5000 });
    expect(line.textContent).toContain("Passed");
    expect(line.textContent).toContain("status 200");
    expect(line.textContent).toContain("42 ms");
    expect(requestsTo(fetchMock, POST)).toHaveLength(1);
  });

  it("shows a blocked test with the reason in plain words", async () => {
    stubApi({
      [GET]: () => ({
        status: 200,
        body: result({
          outcome: "blocked",
          http_status: null,
          response_time_ms: null,
          error: "address_not_allowed",
        }),
      }),
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    const line = await screen.findByTestId("health-test-result");
    expect(line.getAttribute("role")).toBe("alert");
    expect(line.textContent).toContain("Blocked");
    expect(line.textContent).toContain("private or not allowed");
  });

  it("shows a timeout and a refused redirect", async () => {
    stubApi({
      [GET]: () => ({
        status: 200,
        body: result({ outcome: "fail", http_status: null, error: "timeout" }),
      }),
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    expect((await screen.findByTestId("health-test-result")).textContent).toContain(
      "did not answer in time",
    );
    cleanup();
    stubApi({
      [GET]: () => ({
        status: 200,
        body: result({ outcome: "fail", http_status: 302, error: "redirect_refused" }),
      }),
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    expect((await screen.findByTestId("health-test-result")).textContent).toContain(
      "redirects are not followed",
    );
  });

  it("stops polling after a minute with no result and re-enables the button", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = stubApi({
        [GET]: { status: 200, body: null },
        [POST]: { status: 202, body: { queued: true, requested_at: REQUESTED } },
      });
      renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(await screen.findByRole("button", { name: "Test" }));
      expect(await screen.findByRole("button", { name: "Testing…" })).toBeTruthy();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      const notice = await screen.findByText(/No result yet: the test did not finish/);
      expect(notice.getAttribute("role")).toBeNull();
      const button = screen.getByRole("button", { name: "Test" }) as HTMLButtonElement;
      expect(button.disabled).toBe(false);
      const calls = requestsTo(fetchMock, GET).length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(requestsTo(fetchMock, GET)).toHaveLength(calls);
    } finally {
      vi.useRealTimers();
    }
  });

  it("says a check is already running when nothing was queued", async () => {
    stubApi({
      [GET]: { status: 200, body: null },
      [POST]: { status: 202, body: { queued: false, requested_at: REQUESTED } },
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Test" }));
    expect(await screen.findByText(/already running/)).toBeTruthy();
  });

  it("shows a 409 health_url_missing as an alert", async () => {
    stubApi({
      [GET]: { status: 200, body: null },
      [POST]: errorReply(409, "health_url_missing", "No health URL."),
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Test" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Save a health URL");
  });

  it("shows a 403 as an alert", async () => {
    stubApi({
      [GET]: { status: 200, body: null },
      [POST]: errorReply(403, "forbidden", "No."),
    });
    renderWithClient(<HealthTest environmentId="e1" disabled={false} />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Test" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Only an Admin");
  });

  it("is disabled with a reason when told so", async () => {
    stubApi({ [GET]: { status: 200, body: null } });
    renderWithClient(<HealthTest environmentId="e1" disabled disabledReason="Save first." />);
    const button = (await screen.findByRole("button", { name: "Test" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText("Save first.")).toBeTruthy();
  });
});

describe("health URL in the settings form", () => {
  const ENV = {
    id: "e1",
    application_id: "a1",
    environment_type: "production",
    health_url: "https://taskflow.example/healthz",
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
  };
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

  it("sends only the URL, shows a refused URL inline and disables Test while it is unsaved", async () => {
    params = { applicationId: "a1", environmentId: "e1" };
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/applications/a1": { status: 200, body: APP },
      "GET /api/v1/environments/e1": { status: 200, body: ENV },
      "GET /api/v1/applications/a1/environments": { status: 200, body: [ENV] },
      [GET]: { status: 200, body: null },
      "PATCH /api/v1/environments/e1": {
        status: 422,
        body: {
          error: {
            code: "health_url_not_allowed",
            message: "Not allowed.",
            details: { reason: "address_not_allowed" },
          },
        },
      },
    });
    renderWithClient(<EnvironmentSettings />);
    const input = (await screen.findByLabelText("Health URL")) as HTMLInputElement;
    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, "http://10.0.0.1/healthz");
    expect((screen.getByRole("button", { name: "Test" }) as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() =>
      expect(requestsTo(fetchMock, "PATCH /api/v1/environments/e1")).toHaveLength(1),
    );
    const body = await requestsTo(fetchMock, "PATCH /api/v1/environments/e1")[0]!.json();
    expect(body).toEqual({ health_url: "http://10.0.0.1/healthz" });
    expect(await screen.findByText("This address is private or not allowed.")).toBeTruthy();
  });
});
