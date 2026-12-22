// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Dashboard } from "@/components/dashboard/dashboard";
import { formatDateTimeZone } from "@/lib/format";
import type { DashboardSummary } from "@/services/dashboard";
import type { Deployment } from "@/services/deployments";
import { errorReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const SUMMARY = "GET /api/v1/dashboard/summary";
const FROM = "2026-11-22T10:00:00Z";
const TO = "2026-12-22T10:00:00Z";
const RANGE = "from=2026-11-22T10%3A00%3A00Z&to=2026-12-22T10%3A00%3A00Z";

const FAILED: Deployment = {
  id: "d2",
  release_id: "r2",
  environment_id: "e2",
  operation_type: "deploy",
  rollback_of_deployment_id: null,
  status: "failed",
  requested_by: "u1",
  requested_by_name: "Dana Developer",
  reason: null,
  workflow_run_id: 42,
  workflow_url: "https://github.com/acme/taskflow/actions/runs/42",
  error_code: "run_failed",
  error_summary: "The workflow run failed.",
  created_at: "2026-12-01T09:00:00Z",
  dispatched_at: null,
  finished_at: null,
  application_id: "a1",
  application_name: "TaskFlow",
  environment_type: "staging",
  release_version: "1.5.0",
};

const EMPTY: DashboardSummary = {
  range_from: FROM,
  range_to: TO,
  counts: {
    applications: 1,
    succeeded: 0,
    failed: 0,
    unhealthy: 0,
    pending_approvals: 0,
    unhealthy_environments: 0,
    dead_jobs: 0,
  },
  success_rate: null,
  matrix: [],
  recent: [],
  failures: [],
  pending: [],
  dead_jobs: [],
};

const FULL: DashboardSummary = {
  ...EMPTY,
  counts: {
    applications: 2,
    succeeded: 3,
    failed: 1,
    unhealthy: 4,
    pending_approvals: 5,
    unhealthy_environments: 6,
    dead_jobs: 11,
  },
  success_rate: 0.375,
  matrix: [
    {
      application_id: "a1",
      application_name: "TaskFlow",
      environments: [
        {
          id: "e1",
          environment_type: "development",
          health_status: "unhealthy",
          current_deployment_id: "d1",
          current_version: "1.4.0",
          current_status: "succeeded",
        },
        {
          id: "e2",
          environment_type: "staging",
          health_status: "unknown",
          current_deployment_id: null,
          current_version: null,
          current_status: null,
        },
      ],
    },
  ],
  recent: [FAILED],
  failures: [FAILED],
  dead_jobs: [
    {
      id: "j1",
      kind: "deployment.dispatch",
      last_error: "ConnectError",
      attempts: 5,
      updated_at: "2026-12-02T09:00:00Z",
    },
  ],
};

function setup(reply: Parameters<typeof stubApi>[0][string]) {
  const api = stubApi({ [SUMMARY]: reply });
  renderWithClient(<Dashboard />);
  return api;
}

const ok = (body: DashboardSummary) => ({ status: 200, body });

async function href(name: string) {
  return (await screen.findByRole("link", { name })).getAttribute("href");
}

describe("Dashboard", () => {
  it("links every card to the list behind its number, with the returned range", async () => {
    setup(ok(FULL));

    expect(await href("Applications: 2")).toBe("/applications");
    expect(await href("Succeeded: 3")).toBe(`/deployments?status=succeeded&${RANGE}`);
    expect(await href("Failed: 1")).toBe(`/deployments?status=failed&${RANGE}`);
    expect(await href("Unhealthy: 4")).toBe(`/deployments?status=unhealthy&${RANGE}`);
    expect(await href("Pending approvals: 5")).toBe("/approvals");
    expect(await href("Unhealthy environments: 6")).toBe("#environments");
    expect(await href("Dead jobs: 11")).toBe("#dead-jobs");
    expect(screen.getByText("37.5%")).toBeTruthy();
    expect(screen.getByText(/Operational metric/).textContent).toContain(
      "succeeded ÷ (succeeded + failed + unhealthy)",
    );
  });

  it("shows the matrix, the failures and the dead jobs", async () => {
    setup(ok(FULL));

    expect(await href("TaskFlow Development: 1.4.0")).toBe("/deployments/d1");
    expect(screen.getByText("None yet")).toBeTruthy();
    expect(await href("Workflow run of TaskFlow 1.5.0")).toBe(FAILED.workflow_url);
    expect(screen.getByText("deployment.dispatch")).toBeTruthy();
    expect(screen.getByText("ConnectError")).toBeTruthy();
    expect(screen.getByText("Showing 1 of 11.")).toBeTruthy();
    expect(screen.getByText("No requests are waiting for a decision.")).toBeTruthy();
  });

  it("asks for another range when one is picked", async () => {
    const api = setup(ok(FULL));
    await screen.findByRole("link", { name: "Succeeded: 3" });
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));

    await waitFor(() => expect(requestsTo(api, SUMMARY)).toHaveLength(2));
    const days = requestsTo(api, SUMMARY).map((request) => {
      const from = new URL(request.url).searchParams.get("from") ?? "";
      return Math.round((Date.now() - Date.parse(from)) / 86_400_000);
    });
    expect(days).toEqual([30, 7]);
    expect(screen.getByRole("button", { name: "7 days" }).getAttribute("aria-pressed")).toBe(
      "true",
    );
  });

  it("names the zone of a pending approval's expiry", async () => {
    const expiry = "2026-12-23T00:00:00Z";
    const request = {
      deployment_id: "d3",
      application_name: "TaskFlow",
      release_version: "1.6.0",
      environment_type: "production",
      requested_by_name: "Dana Developer",
      approvals: 0,
      min_approvals: 1,
      approval_expires_at: expiry,
    } as DashboardSummary["pending"][number];
    setup(ok({ ...FULL, pending: [request] }));

    const line = await screen.findByText(/Requested by Dana Developer/);
    expect(line.textContent).toContain(`expires ${formatDateTimeZone(expiry)}`);
  });

  it("points an empty workspace to the applications", async () => {
    setup(ok({ ...EMPTY, counts: { ...EMPTY.counts, applications: 0 } }));

    expect(await href("Go to applications")).toBe("/applications");
    expect(screen.queryByRole("heading", { name: "Recent activity" })).toBeNull();
  });

  it("gives each empty panel its own text and no success rate", async () => {
    setup(ok(EMPTY));

    expect(await screen.findByText("No data")).toBeTruthy();
    for (const text of [
      "No active applications.",
      "No deployments yet.",
      "No requests are waiting for a decision.",
      "No failed or unhealthy deployments.",
      "No dead jobs.",
    ]) {
      expect(screen.getByText(text)).toBeTruthy();
    }
  });

  it("shows a rate of zero as a number", async () => {
    setup(ok({ ...EMPTY, success_rate: 0 }));

    expect(await screen.findByText("0%")).toBeTruthy();
    expect(screen.queryByText("No data")).toBeNull();
  });

  it("offers a retry after a server error", async () => {
    setup(errorReply(500, "internal_error", "Down."));

    expect(
      await screen.findByRole("button", { name: /try again/i }, { timeout: 8000 }),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "30 days" })).toBeTruthy();
  }, 10_000);

  it("shows permission denied for a 403", async () => {
    setup(errorReply(403, "forbidden"));

    expect(await screen.findByRole("heading", { name: "You don't have access" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Succeeded/ })).toBeNull();
  });
});
