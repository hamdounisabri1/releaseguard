// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SystemStatusSettings } from "@/components/settings/system-status";
import type { SystemStatus } from "@/services/system";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const HEALTHY: SystemStatus = {
  worker: {
    status: "up",
    last_seen_at: "2026-12-22T10:00:00Z",
    start_command: "docker compose up -d worker",
    dev_start_command: "uv run python -m app.worker",
  },
  migrations: { at_head: true, current: "abc123", head: "abc123" },
  github_app: {
    configured: true,
    source: "store",
    reachability: "reachable",
    checked_at: "2026-12-22T10:00:00Z",
  },
  webhooks: { last_delivery_at: "2026-12-22T09:00:00Z" },
  ai: { enabled: false },
};

function status(overrides: Partial<SystemStatus> = {}) {
  return { status: 200, body: { ...HEALTHY, ...overrides } };
}

function routes(reply: { status: number; body?: unknown }, role: "admin" | "viewer" = "admin") {
  return { "GET /api/v1/auth/me": meReply(role), "GET /api/v1/system/status": reply };
}

describe("SystemStatusSettings", () => {
  it("shows every item with text, and AI off as neutral", async () => {
    stubApi(routes(status()));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("Running")).toBeTruthy();
    expect(screen.getByText("Up to date")).toBeTruthy();
    expect(screen.getByText("Configured and reachable")).toBeTruthy();
    expect(screen.getByText("Receiving deliveries")).toBeTruthy();
    expect(screen.getByText("Off")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the start commands when the worker is down", async () => {
    stubApi(routes(status({ worker: { ...HEALTHY.worker, status: "down", last_seen_at: null } })));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("Not running")).toBeTruthy();
    expect(screen.getByText("The worker has never reported.")).toBeTruthy();
    expect(screen.getByText("docker compose up -d worker")).toBeTruthy();
    expect(screen.getByText("uv run python -m app.worker")).toBeTruthy();
  });

  it("shows no source-checkout command in production, on either card", async () => {
    stubApi(
      routes(
        status({
          worker: {
            ...HEALTHY.worker,
            status: "down",
            last_seen_at: null,
            dev_start_command: null,
          },
          migrations: { at_head: false, current: "old", head: "new" },
        }),
      ),
    );
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("Not running")).toBeTruthy();
    expect(screen.getByText("docker compose up -d worker")).toBeTruthy();
    expect(screen.getByText(/run --rm migrate/)).toBeTruthy();
    expect(screen.queryByText("uv run alembic upgrade head")).toBeNull();
    for (const alert of screen.getAllByRole("alert")) {
      expect(alert.textContent).not.toContain("source checkout");
    }
  });

  it("drops the source-checkout migration command while the production worker runs", async () => {
    stubApi(
      routes(
        status({
          worker: { ...HEALTHY.worker, dev_start_command: null },
          migrations: { at_head: false, current: "old", head: "new" },
        }),
      ),
    );
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("Behind")).toBeTruthy();
    expect(screen.getByText(/run --rm migrate/)).toBeTruthy();
    expect(screen.queryByText("uv run alembic upgrade head")).toBeNull();
    expect(screen.getByRole("alert").textContent).not.toContain("source checkout");
  });

  it("shows the migrate command when migrations are behind", async () => {
    stubApi(routes(status({ migrations: { at_head: false, current: "old", head: "new" } })));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("Behind")).toBeTruthy();
    expect(screen.getByText(/run --rm migrate/)).toBeTruthy();
    expect(screen.getByText("uv run alembic upgrade head")).toBeTruthy();
  });

  it("links to the App setup when no App is configured", async () => {
    stubApi(
      routes(
        status({
          github_app: {
            configured: false,
            source: null,
            reachability: "not_configured",
            checked_at: null,
          },
        }),
      ),
    );
    renderWithClient(<SystemStatusSettings />);
    const link = await screen.findByRole("link", { name: "GitHub App setup page" });
    // `/setup` shows the Create GitHub App step once a workspace exists; `/setup/github-app` is
    // only GitHub's redirect back and fails without its code.
    expect(link.getAttribute("href")).toBe("/setup");
  });

  it("tells what to check when GitHub is unreachable", async () => {
    stubApi(
      routes(
        status({
          github_app: {
            configured: true,
            source: "env",
            reachability: "unreachable",
            checked_at: "2026-12-22T10:00:00Z",
          },
        }),
      ),
    );
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("GitHub unreachable")).toBeTruthy();
    expect(screen.getByText(/outbound HTTPS/)).toBeTruthy();
  });

  it("explains the missing webhook on localhost", async () => {
    stubApi(routes(status({ webhooks: { last_delivery_at: null } })));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText(/GitHub can't reach/)).toBeTruthy();
    expect(screen.getByText(/reconcile sweep/)).toBeTruthy();
    expect(screen.queryByText(/Recent Deliveries/)).toBeNull();
  });

  it("names the webhook URL on a public host", async () => {
    vi.stubGlobal("location", { hostname: "rg.example.org" });
    stubApi(routes(status({ webhooks: { last_delivery_at: null } })));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("https://rg.example.org/api/v1/github/webhooks")).toBeTruthy();
    expect(screen.getByText(/Recent Deliveries/)).toBeTruthy();
  });

  it("shows a loading state first", () => {
    stubApi(routes(status()));
    renderWithClient(<SystemStatusSettings />);
    expect(screen.getByRole("status").textContent).toContain("Loading system status");
  });

  it("shows an error with retry on a 500", { timeout: 15000 }, async () => {
    stubApi(routes(errorReply(500, "internal_error", "Boom.")));
    renderWithClient(<SystemStatusSettings />);
    expect(
      await screen.findByRole("button", { name: /try again/i }, { timeout: 10000 }),
    ).toBeTruthy();
  });

  it("shows an error with retry when the role can't be loaded", { timeout: 15000 }, async () => {
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": errorReply(500, "internal_error", "Boom."),
      "GET /api/v1/system/status": status(),
    });
    renderWithClient(<SystemStatusSettings />);
    expect(
      await screen.findByRole("button", { name: /try again/i }, { timeout: 10000 }),
    ).toBeTruthy();
    expect(screen.queryByText(/Loading system status/)).toBeNull();
    expect(requestsTo(fetchMock, "GET /api/v1/system/status")).toHaveLength(0);
  });

  it("denies a non-Admin and sends no status request", async () => {
    const fetchMock = stubApi(routes(status(), "viewer"));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("You don't have access")).toBeTruthy();
    expect(requestsTo(fetchMock, "GET /api/v1/system/status")).toHaveLength(0);
  });

  it("denies when the API answers 403", async () => {
    stubApi(routes(errorReply(403, "forbidden")));
    renderWithClient(<SystemStatusSettings />);
    expect(await screen.findByText("You don't have access")).toBeTruthy();
  });
});
