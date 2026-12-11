// @vitest-environment jsdom
import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentsTab } from "@/components/environments/environments-tab";
import { errorReply, renderWithClient, stubApi, type Routes } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(cleanup);

function environment(type: string, overrides = {}) {
  return {
    id: `e-${type}`,
    application_id: "a1",
    environment_type: type,
    health_url: `https://${type}.example/healthz`,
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
      requires_approval: false,
      min_approvals: 1,
      approval_ttl_hours: 24,
      require_comment: false,
      promote_from_environment_id: null,
      rollback_requires_approval: false,
    },
    ...overrides,
  };
}

function deployment(id: string, version: string) {
  return { id, release_version: version, status: "succeeded", environment_type: "staging" };
}

function check(id: string, overrides = {}) {
  return {
    id,
    kind: "scheduled",
    outcome: "pass",
    http_status: 200,
    response_time_ms: 31,
    error: null,
    checked_at: "2026-12-11T10:00:00Z",
    deployment_id: null,
    ...overrides,
  };
}

const ENVIRONMENTS = "GET /api/v1/applications/a1/environments";

/** Environments listed out of promotion order on purpose. */
function routes(extra: Routes = {}): Routes {
  return {
    [ENVIRONMENTS]: {
      status: 200,
      body: [
        environment("production", { current_deployment_id: "d-prod" }),
        environment("development", { current_deployment_id: "d-dev" }),
        environment("staging", { current_deployment_id: "d-stg" }),
      ],
    },
    "GET /api/v1/deployments/d-dev": { status: 200, body: deployment("d-dev", "v1.4.0") },
    "GET /api/v1/deployments/d-stg": { status: 200, body: deployment("d-stg", "v1.3.0") },
    "GET /api/v1/deployments/d-prod": { status: 200, body: deployment("d-prod", "v1.3.0") },
    "GET /api/v1/environments/e-development/health-checks": { status: 200, body: [] },
    "GET /api/v1/environments/e-staging/health-checks": { status: 200, body: [] },
    "GET /api/v1/environments/e-production/health-checks": { status: 200, body: [] },
    ...extra,
  };
}

function card(name: string) {
  const heading = screen
    .getAllByRole("heading", { level: 3 })
    .find((h) => h.textContent.startsWith(name));
  if (!heading) throw new Error(`no card ${name}`);
  return heading.closest("[data-slot=card]") as HTMLElement;
}

describe("EnvironmentsTab health and versions", () => {
  it("lists recent checks with the outcome in text and the reason of a failure", async () => {
    stubApi(
      routes({
        "GET /api/v1/environments/e-staging/health-checks": {
          status: 200,
          body: [
            check("c1"),
            check("c2", {
              outcome: "fail",
              http_status: 503,
              error: "unexpected_status",
              checked_at: "2026-12-11T09:59:00Z",
            }),
          ],
        },
      }),
    );
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    const recent = await within(await screenFindCard("Staging")).findByRole("region", {
      name: "Recent checks",
    });
    const table = await within(recent).findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1].textContent).toContain("Passed");
    expect(rows[2].textContent).toContain("Failed");
    expect(rows[2].textContent).toContain("503");
  });

  it("shows the empty state when an environment has no checks yet", async () => {
    stubApi(routes());
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    const recent = await within(await screenFindCard("Development")).findByRole("region", {
      name: "Recent checks",
    });
    expect((await within(recent).findByText("No checks yet")).textContent).toBe("No checks yet");
  });

  it("shows an error for the history while the environment cards stay", async () => {
    stubApi(
      routes({
        "GET /api/v1/environments/e-production/health-checks": errorReply(
          500,
          "internal_error",
          "Something went wrong.",
        ),
      }),
    );
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    const production = await screenFindCard("Production");
    const recent = await within(production).findByRole("region", { name: "Recent checks" });
    expect(await within(recent).findByRole("alert", {}, { timeout: 5000 })).toBeTruthy();
    expect(production.textContent).toContain("Health URL");
    expect(card("Staging").textContent).toContain("Health URL");
  });

  it("shows the current release version as a link, or None yet", async () => {
    stubApi(
      routes({
        [ENVIRONMENTS]: {
          status: 200,
          body: [
            environment("development", { current_deployment_id: "d-dev" }),
            environment("staging"),
          ],
        },
      }),
    );
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    const link = await within(await screenFindCard("Development")).findByRole("link", {
      name: "v1.4.0",
    });
    expect(link.getAttribute("href")).toBe("/deployments/d-dev");
    expect(card("Staging").textContent).toContain("None yet");
  });

  it("compares versions in promotion order and says where one differs", async () => {
    stubApi(routes());
    renderWithClient(<EnvironmentsTab applicationId="a1" />);
    const versions = await screen.findByRole("list", { name: "Versions" });
    await within(versions).findByText("v1.4.0");
    const items = within(versions).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "Developmentv1.4.0",
      "Stagingv1.3.0Differs from Development",
      "Productionv1.3.0",
    ]);
  });
});

async function screenFindCard(name: string): Promise<HTMLElement> {
  await screen.findByRole("heading", { level: 3, name: new RegExp(`^${name}`) });
  return card(name);
}
