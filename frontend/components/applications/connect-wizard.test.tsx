// @vitest-environment jsdom
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectWizard } from "@/components/applications/connect-wizard";
import type { Application } from "@/services/applications";
import type { SetupPullRequest } from "@/services/connection";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));
const nav = vi.hoisted(() => ({ step: null as string | null }));
vi.mock("next/navigation", () => ({
  useParams: () => ({ applicationId: "a1" }),
  useSearchParams: () => new URLSearchParams(nav.step ? { step: nav.step } : {}),
}));

afterEach(() => {
  nav.step = null;
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const NOW = "2026-12-05T10:00:00Z";

function app(overrides: Partial<Application> = {}): Application {
  return {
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
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  };
}

const KEYS = [
  "github_app",
  "repository_listed",
  "repository_id",
  "setup_pull_request",
  "first_release",
  "first_deployment",
] as const;

function connection(githubDone: boolean) {
  return {
    application_id: "a1",
    complete: false,
    items: KEYS.map((key, i) => ({
      key,
      status: i === 0 && githubDone ? "done" : "pending",
      detail: "d",
      fix_hint: null,
      guide_url: null,
    })),
  };
}

function setupRow(overrides: Partial<SetupPullRequest> = {}): SetupPullRequest {
  return {
    id: "s1",
    application_id: "a1",
    status: "requested",
    deploy_method: "ssh_compose",
    base_branch: "main",
    head_branch: "releaseguard/setup",
    pr_number: null,
    pr_url: null,
    permission_url: null,
    error_code: null,
    request_count: 1,
    requested_by: "u1",
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  } as SetupPullRequest;
}

const REPO = {
  application_id: null,
  archived: false,
  default_branch: "main",
  full_name: "acme/shop",
  github_repository_id: 77,
  name: "shop",
  owner: "acme",
  private: false,
  synced_at: NOW,
};

const ENVS = ["development", "staging", "production"].map((t) => ({
  id: `e-${t}`,
  application_id: "a1",
  environment_type: t,
}));

function routes(role: "admin" | "viewer" | "developer", extra: Parameters<typeof stubApi>[0] = {}) {
  return {
    "GET /api/v1/auth/me": meReply(role),
    "GET /api/v1/applications/a1": { status: 200, body: app() },
    "GET /api/v1/applications/a1/connection": { status: 200, body: connection(true) },
    "GET /api/v1/applications/a1/environments": { status: 200, body: ENVS },
    "GET /api/v1/applications/a1/setup-pr": errorReply(404, "not_found"),
    ...extra,
  };
}

const POST = "POST /api/v1/applications/a1/setup-pr";

async function openStep(user: ReturnType<typeof userEvent.setup>, name: RegExp) {
  await user.click(await screen.findByRole("button", { name }));
}

describe("ConnectWizard", () => {
  beforeEach(() => {
    vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn(async () => undefined) } });
  });

  it("shows GitHub as done, and an Admin link or an ask when it is not", async () => {
    stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1/connection": { status: 200, body: connection(false) },
      }),
    );
    renderWithClient(<ConnectWizard />);
    const link = await screen.findByRole("link", { name: "Connect GitHub in Settings" });
    expect(link.getAttribute("href")).toBe("/settings/github");
    cleanup();
    stubApi(
      routes("developer", {
        "GET /api/v1/applications/a1/connection": { status: 200, body: connection(false) },
      }),
    );
    renderWithClient(<ConnectWizard />);
    expect((await screen.findByText(/Ask an Admin to connect GitHub/)).textContent).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Connect GitHub in Settings" })).toBeNull();
  });

  it("saves the picked repository with a PATCH", async () => {
    const fetchMock = stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1": { status: 200, body: app({ repository_id: null }) },
        "GET /api/v1/integrations/github/repositories": {
          status: 200,
          body: { items: [REPO], total: 1 },
        },
        "GET /api/v1/integrations": { status: 200, body: [] },
        "PATCH /api/v1/applications/a1": { status: 200, body: app({ repository_id: 77 }) },
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Repository/);
    await user.click(await screen.findByRole("button", { name: /acme\/shop/ }));
    await user.click(screen.getByRole("button", { name: "Use this repository" }));
    await waitFor(() =>
      expect(requestsTo(fetchMock, "PATCH /api/v1/applications/a1")).toHaveLength(1),
    );
    const body = await requestsTo(fetchMock, "PATCH /api/v1/applications/a1")[0]?.json();
    expect(body).toEqual({
      repository_owner: "acme",
      repository_name: "shop",
      repository_id: 77,
    });
  });

  it("shows a 422 repository_mismatch from the save", async () => {
    stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1": { status: 200, body: app({ repository_id: null }) },
        "GET /api/v1/integrations/github/repositories": {
          status: 200,
          body: { items: [REPO], total: 1 },
        },
        "GET /api/v1/integrations": { status: 200, body: [] },
        "PATCH /api/v1/applications/a1": errorReply(422, "repository_mismatch"),
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Repository/);
    await user.click(await screen.findByRole("button", { name: /acme\/shop/ }));
    await user.click(screen.getByRole("button", { name: "Use this repository" }));
    expect((await screen.findByRole("alert")).textContent).toContain("doesn't match");
  });

  it("lists the environments in order", async () => {
    stubApi(routes("admin"));
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Environments/);
    const links = await screen.findAllByRole("link", { name: /Configure/ });
    expect(links.map((l) => l.getAttribute("aria-label"))).toEqual([
      "Configure Development",
      "Configure Staging",
      "Configure Production",
    ]);
  });

  it("sends the chosen deploy method and shows the opened pull request after polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let polls = 0;
    const fetchMock = stubApi(
      routes("admin", {
        [POST]: { status: 202, body: setupRow({ deploy_method: "custom" }) },
        "GET /api/v1/applications/a1/setup-pr": () => {
          polls += 1;
          return polls < 2
            ? errorReply(404, "not_found")
            : {
                status: 200,
                body: setupRow({
                  status: "opened",
                  pr_number: 7,
                  pr_url: "https://github.com/acme/taskflow/pull/7",
                }),
              };
        },
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Setup pull request/);
    await user.click(await screen.findByRole("radio", { name: /Custom/ }));
    await user.click(screen.getByRole("button", { name: "Open setup pull request" }));
    expect(await requestsTo(fetchMock, POST)[0]?.json()).toEqual({ deploy_method: "custom" });
    expect(await screen.findByText(/Opening the pull request/)).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });
    const link = await screen.findByRole("link", { name: /#7/ });
    expect(link.getAttribute("href")).toBe("https://github.com/acme/taskflow/pull/7");
  });

  it("shows the permission link on needs_permission and requests again", async () => {
    const fetchMock = stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1/setup-pr": {
          status: 200,
          body: setupRow({
            status: "needs_permission",
            permission_url: "https://github.com/settings/installations/9/permissions/update",
          }),
        },
        [POST]: { status: 202, body: setupRow() },
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Setup pull request/);
    const link = await screen.findByRole("link", { name: /Accept the new permissions on GitHub/ });
    expect(link.getAttribute("href")).toBe(
      "https://github.com/settings/installations/9/permissions/update",
    );
    await user.click(screen.getByRole("button", { name: "Request again" }));
    await waitFor(() => expect(requestsTo(fetchMock, POST)).toHaveLength(1));
  });

  it("explains a failed setup by its error_code", async () => {
    stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1/setup-pr": {
          status: 200,
          body: setupRow({ status: "failed", error_code: "branch_refused" }),
        },
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Setup pull request/);
    expect((await screen.findByRole("alert")).textContent).toContain("releaseguard/setup");
  });

  it("shows a 409 repository_id_required from the request", async () => {
    stubApi(routes("admin", { [POST]: errorReply(409, "repository_id_required") }));
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Setup pull request/);
    await user.click(await screen.findByRole("button", { name: "Open setup pull request" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Pick the repository");
  });

  it("switches the manual steps to PowerShell and copies the command", async () => {
    stubApi(routes("admin"));
    const user = userEvent.setup();
    renderWithClient(<ConnectWizard />);
    await openStep(user, /Setup pull request/);
    await user.click((await screen.findAllByRole("tab", { name: "PowerShell" }))[1]!);
    const shown = screen.getAllByText(/Get-Content -Raw releaseguard_deploy/);
    expect(shown.length).toBeGreaterThan(0);
    await user.click(screen.getAllByRole("button", { name: "Copy" })[0]!);
    expect(await screen.findByText("Copied")).toBeTruthy();
  });

  it("opens step 5 for ?step=setup-pr", async () => {
    nav.step = "setup-pr";
    stubApi(routes("admin"));
    renderWithClient(<ConnectWizard />);
    expect((await screen.findAllByRole("tab", { name: "PowerShell" })).length).toBeGreaterThan(0);
  });

  it("opens step 1 for an unknown ?step=", async () => {
    nav.step = "bogus";
    stubApi(routes("admin"));
    renderWithClient(<ConnectWizard />);
    await screen.findByRole("button", { name: /Setup pull request/ });
    expect(screen.queryByRole("tab", { name: "PowerShell" })).toBeNull();
  });

  it("denies a viewer and sends nothing but /auth/me", async () => {
    const fetchMock = stubApi(routes("viewer"));
    renderWithClient(<ConnectWizard />);
    expect((await screen.findByText(/You don't have access/)).textContent).toBeTruthy();
    expect(fetchMock.mock.calls).toHaveLength(1);
  });

  it("shows the archived state", async () => {
    stubApi(
      routes("admin", {
        "GET /api/v1/applications/a1": { status: 200, body: app({ status: "archived" }) },
      }),
    );
    renderWithClient(<ConnectWizard />);
    expect(await screen.findByText("This application is archived")).toBeTruthy();
  });

  it("shows not found for an unknown application", async () => {
    stubApi(
      routes("admin", { "GET /api/v1/applications/a1": errorReply(404, "not_found", "Nope.") }),
    );
    renderWithClient(<ConnectWizard />);
    expect(await screen.findByText(/not found/i)).toBeTruthy();
  });
});
