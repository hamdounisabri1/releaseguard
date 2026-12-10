// @vitest-environment jsdom
import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeploymentDetails } from "@/components/deployments/deployment-details";
import {
  DEPLOYMENT_POLL_MS,
  DEPLOYMENT_STATUS,
  type DeploymentStatus,
  deploymentPollInterval,
} from "@/lib/deployment-status";
import type { Deployment, DeploymentEvent } from "@/services/deployments";
import { errorReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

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

const CREATED = event("ev1", null, "queued", "user");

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
