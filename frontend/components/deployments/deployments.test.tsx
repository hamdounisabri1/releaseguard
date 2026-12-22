// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeploymentDetails } from "@/components/deployments/deployment-details";
import { DeploymentHealthChecks } from "@/components/deployments/deployment-health-checks";
import {
  DEPLOYMENT_POLL_MS,
  DEPLOYMENT_STATUS,
  type DeploymentStatus,
  deploymentPollInterval,
} from "@/lib/deployment-status";
import { makeQueryClient } from "@/lib/query-client";
import type { Deployment, DeploymentEvent } from "@/services/deployments";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => params,
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  params = {};
});

const DID = "22222222-2222-4222-8222-222222222222";
const FOREIGN = "99999999-9999-4999-8999-999999999999";

const DEPLOYMENT: Deployment = {
  id: DID,
  release_id: "r1",
  environment_id: "e-staging",
  operation_type: "deploy",
  rollback_of_deployment_id: null,
  status: "queued",
  requested_by: "u1",
  requested_by_name: "Dana Developer",
  reason: null,
  workflow_run_id: null,
  workflow_url: null,
  error_code: null,
  error_summary: null,
  created_at: "2026-12-01T09:00:00Z",
  dispatched_at: null,
  finished_at: null,
  application_id: "a1",
  application_name: "TaskFlow",
  environment_type: "staging",
  release_version: "1.4.0",
};

function event(
  id: string,
  from: DeploymentStatus | null,
  to: DeploymentStatus,
  source: DeploymentEvent["source"] = "worker",
): DeploymentEvent {
  return {
    id,
    from_status: from,
    to_status: to,
    source,
    actor_id: source === "user" ? "u1" : null,
    actor_name: source === "user" ? "Dana Developer" : null,
    details: {},
    created_at: "2026-12-01T09:00:00Z",
  };
}

const AI_OFF = { status: 200, body: { enabled: false, in_progress: false, report: null } };
const CREATED = event("ev1", null, "queued", "user");
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 };
const ORIGINAL_ID = "33333333-3333-4333-8333-333333333333";
const ROLLBACK_ID = "44444444-4444-4444-8444-444444444444";
const ORIGINAL: Deployment = {
  ...DEPLOYMENT,
  id: ORIGINAL_ID,
  status: "unhealthy",
  release_version: "1.5.0",
};
const ROLLBACK: Deployment = {
  ...DEPLOYMENT,
  id: ROLLBACK_ID,
  operation_type: "rollback",
  rollback_of_deployment_id: ORIGINAL_ID,
  status: "succeeded",
  release_version: "1.3.0",
};

/** Replies that walk the deployment through `steps`, one step per poll (then stay on the last). */
function walk(steps: Array<{ deployment: Partial<Deployment>; events: DeploymentEvent[] }>) {
  let detail = 0;
  let timeline = 0;
  const at = (n: number) => steps[Math.min(n, steps.length - 1)];
  return stubApi({
    [`GET /api/v1/deployments/${DID}`]: () => ({
      status: 200,
      body: { ...DEPLOYMENT, ...at(detail++).deployment },
    }),
    [`GET /api/v1/deployments/${DID}/events`]: () => ({ status: 200, body: at(timeline++).events }),
    "GET /api/v1/audit-logs": {
      status: 200,
      body: { items: [], total: 0, page: 1, page_size: 20 },
    },
    "GET /api/v1/deployments": { status: 200, body: EMPTY_PAGE },
    "GET /api/v1/environments/e-staging/health-checks": { status: 200, body: [] },
    [`GET /api/v1/deployments/${DID}/ai-analysis`]: AI_OFF,
    "GET /api/v1/auth/me": meReply("developer"),
  });
}

describe("deploymentPollInterval", () => {
  const statuses = Object.keys(DEPLOYMENT_STATUS) as DeploymentStatus[];

  it.each(["queued", "deploying", "verifying"] as const)("polls while %s", (status) => {
    expect(deploymentPollInterval(status)).toBe(DEPLOYMENT_POLL_MS);
  });

  it.each(statuses.filter((s) => !["queued", "deploying", "verifying"].includes(s)))(
    "stops on %s",
    (status) => {
      expect(deploymentPollInterval(status)).toBe(false);
    },
  );

  it("doesn't poll before anything has loaded", () => {
    expect(deploymentPollInterval(undefined)).toBe(false);
  });
});

describe("DeploymentDetails", () => {
  it("shows environment and version next to the status, and the timeline", async () => {
    params = { deploymentId: DID };
    walk([{ deployment: {}, events: [CREATED] }]);
    renderWithClient(<DeploymentDetails />);

    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading.textContent).toContain("Deploy 1.4.0 to Staging");
    expect(heading.textContent).toContain("Queued");
    const timeline = screen.getByRole("list", { name: "State timeline" });
    expect(timeline.textContent).toContain("Created by Dana Developer");
  });

  it("moves through the states live, then stops polling on a terminal state", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    params = { deploymentId: DID };
    const deploying = [CREATED, event("ev2", "queued", "deploying")];
    const failed = [...deploying, event("ev3", "deploying", "failed", "webhook")];
    const fetchMock = walk([
      { deployment: {}, events: [CREATED] },
      { deployment: { status: "deploying" }, events: deploying },
      {
        deployment: {
          status: "failed",
          error_code: "run_failed",
          error_summary: "The deploy run finished with conclusion 'failure'.",
        },
        events: failed,
      },
    ]);
    renderWithClient(<DeploymentDetails />);
    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading.textContent).toContain("Queued");

    await act(() => vi.advanceTimersByTimeAsync(DEPLOYMENT_POLL_MS));
    expect(heading.textContent).toContain("Deploying");
    expect(screen.getByRole("list", { name: "State timeline" }).children).toHaveLength(2);

    await act(() => vi.advanceTimersByTimeAsync(DEPLOYMENT_POLL_MS));
    expect(heading.textContent).toContain("Failed");
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("run_failed");
    expect(alert.textContent).toContain("conclusion 'failure'");
    expect(screen.getByRole("list", { name: "State timeline" }).children).toHaveLength(3);

    const polls = requestsTo(fetchMock, `GET /api/v1/deployments/${DID}`).length;
    await act(() => vi.advanceTimersByTimeAsync(DEPLOYMENT_POLL_MS * 5));
    expect(requestsTo(fetchMock, `GET /api/v1/deployments/${DID}`)).toHaveLength(polls);
  });

  it("lists the verification checks on the Health checks tab", async () => {
    params = { deploymentId: DID };
    const fetchMock = stubApi({
      [`GET /api/v1/deployments/${DID}`]: { status: 200, body: DEPLOYMENT },
      [`GET /api/v1/deployments/${DID}/events`]: { status: 200, body: [CREATED] },
      "GET /api/v1/deployments": { status: 200, body: EMPTY_PAGE },
      "GET /api/v1/environments/e-staging/health-checks": {
        status: 200,
        body: [
          {
            id: "h1",
            checked_at: "2026-12-01T09:05:00Z",
            deployment_id: DID,
            kind: "verification",
            outcome: "pass",
            http_status: 200,
            response_time_ms: 41,
            error: null,
          },
        ],
      },
    });
    renderWithClient(<DeploymentDetails />);

    const tab = await screen.findByRole("tab", { name: "Health checks" });
    await act(async () => {
      tab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      tab.focus();
      tab.click();
    });

    expect(await screen.findByText("Verification")).toBeTruthy();
    expect(screen.getByText("Passed")).toBeTruthy();
    const [request] = requestsTo(fetchMock, "GET /api/v1/environments/e-staging/health-checks");
    expect(new URL(request.url).searchParams.get("deployment_id")).toBe(DID);
    // Scheduled checks carry the environment's current deployment id too: ask for verification only.
    expect(new URL(request.url).searchParams.get("kind")).toBe("verification");
  });

  it("fetches the checks once more when the deployment turns terminal", async () => {
    const check = {
      id: "h1",
      checked_at: "2026-12-01T09:05:00Z",
      deployment_id: DID,
      kind: "verification",
      outcome: "fail",
      http_status: 503,
      response_time_ms: 41,
      error: null,
    };
    let calls = 0;
    const fetchMock = stubApi({
      "GET /api/v1/environments/e-staging/health-checks": () => ({
        status: 200,
        body: calls++ === 0 ? [] : [check],
      }),
    });
    const client = makeQueryClient();
    const ui = (status: DeploymentStatus) => (
      <QueryClientProvider client={client}>
        <DeploymentHealthChecks environmentId="e-staging" deploymentId={DID} status={status} />
      </QueryClientProvider>
    );
    const view = render(ui("verifying"));
    expect(await screen.findByText("No health checks for this deployment")).toBeTruthy();

    view.rerender(ui("unhealthy"));

    expect(await screen.findByText("Verification")).toBeTruthy();
    expect(requestsTo(fetchMock, "GET /api/v1/environments/e-staging/health-checks")).toHaveLength(
      2,
    );
  });

  it("shows an empty state for a deployment without health checks", async () => {
    params = { deploymentId: DID };
    walk([{ deployment: {}, events: [CREATED] }]);
    renderWithClient(<DeploymentDetails />);

    const tab = await screen.findByRole("tab", { name: "Health checks" });
    await act(async () => {
      tab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      tab.focus();
      tab.click();
    });

    expect(await screen.findByText("No health checks for this deployment")).toBeTruthy();
  });

  it("links a rollback to the deployment it replaced", async () => {
    params = { deploymentId: ROLLBACK_ID };
    stubApi({
      [`GET /api/v1/deployments/${ROLLBACK_ID}`]: { status: 200, body: ROLLBACK },
      [`GET /api/v1/deployments/${ROLLBACK_ID}/events`]: { status: 200, body: [CREATED] },
      [`GET /api/v1/deployments/${ORIGINAL_ID}`]: { status: 200, body: ORIGINAL },
      "GET /api/v1/deployments": { status: 200, body: EMPTY_PAGE },
    });
    renderWithClient(<DeploymentDetails />);

    const link = await screen.findByRole("link", { name: /1\.5\.0 \(Staging\)/ });
    expect(link.getAttribute("href")).toBe(`/deployments/${ORIGINAL_ID}`);
    const related = screen.getByRole("list", { name: "Related deployments" });
    expect(related.textContent).toContain("Rollback of");
    expect(related.textContent).toContain("Unhealthy");
  });

  it("links a failed deployment to the rollback made from it", async () => {
    params = { deploymentId: ORIGINAL_ID };
    const fetchMock = stubApi({
      [`GET /api/v1/deployments/${ORIGINAL_ID}`]: { status: 200, body: ORIGINAL },
      [`GET /api/v1/deployments/${ORIGINAL_ID}/events`]: { status: 200, body: [CREATED] },
      [`GET /api/v1/deployments/${ORIGINAL_ID}/ai-analysis`]: AI_OFF,
      "GET /api/v1/auth/me": meReply("developer"),
      "GET /api/v1/deployments": {
        status: 200,
        body: { ...EMPTY_PAGE, items: [ROLLBACK], total: 1 },
      },
    });
    renderWithClient(<DeploymentDetails />);

    const link = await screen.findByRole("link", { name: "1.3.0" });
    expect(link.getAttribute("href")).toBe(`/deployments/${ROLLBACK_ID}`);
    const related = screen.getByRole("list", { name: "Related deployments" });
    expect(related.textContent).toContain("Rolled back by");
    expect(related.textContent).toContain("Succeeded");
    const [request] = requestsTo(fetchMock, "GET /api/v1/deployments");
    expect(new URL(request.url).searchParams.get("rollback_of_deployment_id")).toBe(ORIGINAL_ID);
  });

  it("asks for an AI analysis only for a Failed or Unhealthy deployment", async () => {
    params = { deploymentId: DID };
    const ok = walk([{ deployment: { status: "succeeded" }, events: [CREATED] }]);
    renderWithClient(<DeploymentDetails />);
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByText("AI analysis")).toBeNull();
    expect(requestsTo(ok, `GET /api/v1/deployments/${DID}/ai-analysis`)).toHaveLength(0);
    cleanup();

    walk([{ deployment: { status: "failed" }, events: [CREATED] }]);
    renderWithClient(<DeploymentDetails />);
    expect(await screen.findByText("AI analysis")).toBeTruthy();
    expect(await screen.findByText("AI assistant isn't configured")).toBeTruthy();
  });

  it("shows no related deployments for a plain deployment", async () => {
    params = { deploymentId: DID };
    walk([{ deployment: {}, events: [CREATED] }]);
    renderWithClient(<DeploymentDetails />);

    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("list", { name: "Related deployments" })).toBeNull();
  });

  it("shows not-found for a malformed id without asking the API", async () => {
    params = { deploymentId: "abc" };
    const fetchMock = stubApi({});
    renderWithClient(<DeploymentDetails />);

    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(fetchMock.mock.calls).toHaveLength(0);
  });

  it("shows not-found for another workspace's deployment", async () => {
    params = { deploymentId: FOREIGN };
    stubApi({
      [`GET /api/v1/deployments/${FOREIGN}`]: errorReply(404, "not_found", "Not found."),
      [`GET /api/v1/deployments/${FOREIGN}/events`]: errorReply(404, "not_found", "Not found."),
    });
    renderWithClient(<DeploymentDetails />);

    expect(await screen.findByText("Not found")).toBeTruthy();
  });
});
