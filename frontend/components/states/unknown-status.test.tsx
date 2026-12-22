// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApplicationStatusBadge } from "@/components/applications/application-status-badge";
import { ChecklistItem } from "@/components/applications/connection-checklist-item";
import { DeploymentDetails } from "@/components/deployments/deployment-details";
import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { DeploymentTimeline } from "@/components/deployments/deployment-timeline";
import { HealthBadge } from "@/components/environments/environment-labels";
import { HealthTestResultLine } from "@/components/environments/health-test";
import { GitHubIntegrationSettings } from "@/components/settings/github-integration";
import { meReply, renderWithClient, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const DID = "22222222-2222-4222-8222-222222222222";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => ({ deploymentId: DID }),
  useSearchParams: () => new URLSearchParams(),
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/** A value this build doesn't know, as a newer API could send it. */
function unknown<T>(value: string): T {
  return value as T;
}

describe("unknown values", () => {
  it.each([
    ["half_done", "Half done"],
    ["constructor", "Constructor"],
  ])("renders the deployment status %s as neutral text", (status, label) => {
    const { container } = render(<DeploymentStatusBadge status={unknown(status)} />);
    expect(container.textContent).toContain(label);
    expect(container.innerHTML).toContain("bg-muted");
  });

  it("renders an unknown environment health as Unknown", () => {
    const { container } = render(<HealthBadge status={unknown("constructor")} />);
    expect(container.textContent).toContain("Unknown");
  });

  it("doesn't call an unknown application status Active or Archived", () => {
    const { container } = render(<ApplicationStatusBadge status={unknown("on_hold")} />);
    expect(container.textContent).toBe("On hold");
  });

  it("renders an unknown checklist item by name, with its detail and Check but no action", async () => {
    stubApi({ "GET /api/v1/auth/me": meReply("admin") });
    renderWithClient(
      <ul>
        <ChecklistItem
          item={{
            key: unknown("branch_rules"),
            status: "pending",
            detail: "Protect the default branch.",
            fix_hint: null,
            guide_url: null,
          }}
          applicationId="a1"
          checked={null}
          onCheck={async () => {}}
        />
      </ul>,
    );
    expect(await screen.findByRole("button", { name: "Check Branch rules" })).toBeTruthy();
    expect(screen.getByText("Protect the default branch.")).toBeTruthy();
    expect(screen.queryByText("How to do it")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("names an unknown timeline source instead of leaving it blank", () => {
    render(
      <DeploymentTimeline
        events={[
          {
            id: "ev1",
            actor_id: null,
            actor_name: null,
            created_at: "2026-12-22T10:00:00Z",
            details: {},
            from_status: "queued",
            to_status: "deploying",
            source: unknown("scheduler"),
          },
        ]}
      />,
    );
    expect(screen.getByRole("list", { name: "State timeline" }).textContent).toContain("Scheduler");
  });

  it("doesn't call an unknown check outcome Failed or Passed", () => {
    render(
      <HealthTestResultLine
        result={{
          outcome: unknown("skipped"),
          error: null,
          http_status: null,
          response_time_ms: null,
          checked_at: "2026-12-22T10:00:00Z",
        }}
      />,
    );
    const line = screen.getByRole("status");
    expect(line.textContent).toContain("Unknown");
    expect(line.textContent).not.toMatch(/Failed|Passed/);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("doesn't call a linked installation with an unknown status Not connected", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/integrations": {
        status: 200,
        body: [
          {
            id: "i1",
            provider: "github",
            installation_id: 4242,
            status: "suspended",
            account_login: "acme",
            permissions_summary: {},
            created_at: "2026-11-30T09:00:00Z",
            connected_at: null,
            disconnected_at: null,
          },
        ],
      },
      "GET /api/v1/integrations/github/install-url": { status: 200, body: { url: null } },
      "GET /api/v1/system/status": { status: 500, body: {} },
      "GET /api/v1/integrations/github/repositories": {
        status: 200,
        body: { items: [], page: 1, page_size: 100, total: 0 },
      },
      "GET /api/v1/applications": {
        status: 200,
        body: { items: [], page: 1, page_size: 100, total: 0 },
      },
    });
    renderWithClient(<GitHubIntegrationSettings />);

    expect(await screen.findByText("Unknown status")).toBeTruthy();
    expect(screen.queryByText("Not connected")).toBeNull();
    expect(screen.queryByText(/once GitHub confirms/)).toBeNull();
  });

  it("titles an unknown error code as a failed deployment and still shows the code", async () => {
    stubApi({
      [`GET /api/v1/deployments/${DID}`]: {
        status: 200,
        body: {
          id: DID,
          release_id: "r1",
          environment_id: "e-staging",
          operation_type: "deploy",
          rollback_of_deployment_id: null,
          status: "failed",
          requested_by: "u1",
          requested_by_name: "Dana Developer",
          reason: null,
          workflow_run_id: null,
          workflow_url: null,
          error_code: "constructor",
          error_summary: "Something new went wrong.",
          created_at: "2026-12-01T09:00:00Z",
          dispatched_at: null,
          finished_at: null,
          application_id: "a1",
          application_name: "TaskFlow",
          environment_type: "staging",
          release_version: "1.4.0",
        },
      },
      [`GET /api/v1/deployments/${DID}/events`]: { status: 200, body: [] },
      [`GET /api/v1/deployments/${DID}/ai-analysis`]: {
        status: 200,
        body: { enabled: false, in_progress: false, report: null },
      },
      "GET /api/v1/audit-logs": {
        status: 200,
        body: { items: [], total: 0, page: 1, page_size: 20 },
      },
      "GET /api/v1/deployments": {
        status: 200,
        body: { items: [], total: 0, page: 1, page_size: 20 },
      },
      "GET /api/v1/environments/e-staging/health-checks": { status: 200, body: [] },
      "GET /api/v1/auth/me": meReply("developer"),
    });
    renderWithClient(<DeploymentDetails />);

    const alert = (await screen.findByText("The deployment failed")).closest('[role="alert"]');
    expect(alert?.textContent).toContain("Error code constructor");
    expect(alert?.textContent).toContain("Something new went wrong.");
  });
});
