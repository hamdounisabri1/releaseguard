// @vitest-environment jsdom
import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApplicationDetails } from "@/components/applications/application-details";
import { ApplicationsList, matchesSearch } from "@/components/applications/applications-list";
import type { Application, Environment } from "@/services/applications";
import type { InstallationRepository } from "@/services/integrations";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const routerPush = vi.fn();
let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: routerPush, replace: vi.fn() }),
  useParams: () => params,
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  routerPush.mockReset();
  params = {};
});

function application(overrides: Partial<Application> = {}): Application {
  return {
    id: "a1",
    name: "TaskFlow",
    description: "Sample task app",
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
    ...overrides,
  };
}

function environment(overrides: Partial<Environment> = {}): Environment {
  return {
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
    health_status: "unknown",
    consecutive_failures: 0,
    current_deployment_id: null,
    last_checked_at: null,
    next_check_at: null,
    created_at: "2026-11-27T09:00:00Z",
    policy: {
      auto_deploy_on_release: false,
      requires_approval: true,
      min_approvals: 1,
      approval_ttl_hours: 24,
      require_comment: false,
      promote_from_environment_id: null,
      rollback_requires_approval: false,
    },
    ...overrides,
  };
}

function page(items: Application[]) {
  return { status: 200, body: { items, page: 1, page_size: 100, total: items.length } };
}

const NOT_CONNECTED = errorReply(409, "github_not_connected", "GitHub isn't connected.");

function repo(overrides: Partial<InstallationRepository> = {}): InstallationRepository {
  return {
    github_repository_id: 501,
    owner: "acme",
    name: "shop",
    full_name: "acme/shop",
    private: true,
    archived: false,
    default_branch: "develop",
    application_id: null,
    synced_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

function repoPage(items: InstallationRepository[]) {
  return { status: 200, body: { items, page: 1, page_size: 100, total: items.length } };
}

const INTEGRATION = {
  id: "i1",
  provider: "github",
  installation_id: 4242,
  status: "active",
  account_login: "acme",
  permissions_summary: {},
  created_at: "2026-11-30T09:00:00Z",
  connected_at: "2026-11-30T09:01:00Z",
  disconnected_at: null,
};

const APPS = [
  application(),
  application({
    id: "a2",
    name: "Billing",
    description: "",
    repository_owner: "acme",
    repository_name: "billing-api",
  }),
];

describe("matchesSearch", () => {
  it("matches name, description and owner/name, ignoring case and spaces", () => {
    expect(matchesSearch(APPS[0], "  TASK ")).toBe(true);
    expect(matchesSearch(APPS[0], "sample")).toBe(true);
    expect(matchesSearch(APPS[1], "acme/billing")).toBe(true);
    expect(matchesSearch(APPS[1], "taskflow")).toBe(false);
    expect(matchesSearch(APPS[1], "")).toBe(true);
  });
});

describe("ApplicationsList", () => {
  it("lists applications and filters them by the search", async () => {
    stubApi({ "GET /api/v1/auth/me": meReply("admin"), "GET /api/v1/applications": page(APPS) });
    renderWithClient(<ApplicationsList />);

    const link = await screen.findByRole("link", { name: "TaskFlow" });
    expect(link.getAttribute("href")).toBe("/applications/a1");
    expect(screen.getByRole("link", { name: "Billing" })).toBeTruthy();

    await userEvent.setup().type(screen.getByLabelText("Search applications"), "billing");
    expect(screen.queryByRole("link", { name: "TaskFlow" })).toBeNull();
    expect(screen.getByRole("link", { name: "Billing" })).toBeTruthy();
  });

  it("says so when the search matches nothing", async () => {
    stubApi({ "GET /api/v1/auth/me": meReply("admin"), "GET /api/v1/applications": page(APPS) });
    renderWithClient(<ApplicationsList />);
    await screen.findByRole("link", { name: "TaskFlow" });

    await userEvent.setup().type(screen.getByLabelText("Search applications"), "zzz");
    expect(screen.getByText("No matching applications")).toBeTruthy();
  });

  it("shows the empty state when there are no applications", async () => {
    stubApi({ "GET /api/v1/auth/me": meReply("admin"), "GET /api/v1/applications": page([]) });
    renderWithClient(<ApplicationsList />);
    expect(await screen.findByText("No active applications")).toBeTruthy();
    expect(screen.getByText(/Archived ones show with Show archived/)).toBeTruthy();
  });

  it("says when the list shows only the first page", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("viewer"),
      "GET /api/v1/applications": {
        status: 200,
        body: { items: APPS, page: 1, page_size: 100, total: 120 },
      },
    });
    renderWithClient(<ApplicationsList />);
    expect(await screen.findByText(/Showing the first 2 of 120 applications/)).toBeTruthy();
  });

  it("shows the loading state, then the error state with a retry on a 5xx", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/applications": errorReply(503, "unavailable", "Down."),
    });
    renderWithClient(<ApplicationsList />);
    expect(screen.getByText("Loading applications…")).toBeTruthy();
    expect(
      await screen.findByRole("button", { name: "Try again" }, { timeout: 5000 }),
    ).toBeTruthy();
  });

  it("asks for archived applications when 'Show archived' is on", async () => {
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/applications": (request) =>
        new URL(request.url).searchParams.get("include_archived") === "true"
          ? page([...APPS, application({ id: "a3", name: "Old", status: "archived" })])
          : page(APPS),
    });
    renderWithClient(<ApplicationsList />);
    await screen.findByRole("link", { name: "TaskFlow" });

    await userEvent.setup().click(screen.getByRole("switch", { name: "Show archived" }));
    expect(await screen.findByRole("link", { name: "Old" })).toBeTruthy();
    expect(screen.getByText("Archived")).toBeTruthy();
    const urls = requestsTo(fetchMock, "GET /api/v1/applications").map((r) => r.url);
    expect(urls.some((url) => url.includes("include_archived=true"))).toBe(true);
  });

  it.each(["viewer", "reviewer"] as const)(
    "shows a %s no create or archive controls",
    async (role) => {
      stubApi({ "GET /api/v1/auth/me": meReply(role), "GET /api/v1/applications": page(APPS) });
      renderWithClient(<ApplicationsList />);
      await screen.findByRole("link", { name: "TaskFlow" });
      expect(screen.queryByRole("button", { name: /new application/i })).toBeNull();
      expect(screen.queryByRole("button", { name: /archive/i })).toBeNull();
    },
  );

  it("creates an application and opens it", async () => {
    let created = false;
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("developer"),
      "GET /api/v1/integrations/github/repositories": NOT_CONNECTED,
      "GET /api/v1/applications": () => page(created ? [...APPS, application({ id: "a9" })] : APPS),
      "POST /api/v1/applications": () => {
        created = true;
        return { status: 201, body: application({ id: "a9", name: "Shop" }) };
      },
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await user.click(await screen.findByRole("button", { name: "New application" }));

    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Name"), "Shop");
    await user.type(within(dialog).getByLabelText("Repository owner"), "acme");
    await user.type(within(dialog).getByLabelText("Repository name"), "shop");
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));

    await waitFor(() => expect(routerPush).toHaveBeenCalledWith("/applications/a9"));
    const [request] = requestsTo(fetchMock, "POST /api/v1/applications");
    expect(await request.json()).toMatchObject({
      name: "Shop",
      repository_owner: "acme",
      repository_name: "shop",
      default_branch: "main",
      deploy_workflow_path: ".github/workflows/deploy.yml",
    });
    // The list was refetched after the create.
    expect(requestsTo(fetchMock, "GET /api/v1/applications").length).toBeGreaterThan(1);
  });

  it("checks the form before sending it", async () => {
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/integrations/github/repositories": NOT_CONNECTED,
      "GET /api/v1/applications": page(APPS),
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await user.click(await screen.findByRole("button", { name: "New application" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Repository owner"), "-bad");
    await user.type(within(dialog).getByLabelText("Repository name"), "..");
    const branch = within(dialog).getByLabelText("Default branch");
    await user.clear(branch);
    await user.type(branch, "release..1");
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));

    expect(await within(dialog).findByText("Enter a name.")).toBeTruthy();
    expect(within(dialog).getByText("Enter a GitHub user or organization name.")).toBeTruthy();
    expect(within(dialog).getByText("Enter a GitHub repository name.")).toBeTruthy();
    expect(within(dialog).getByText("Enter a valid branch name.")).toBeTruthy();
    expect(requestsTo(fetchMock, "POST /api/v1/applications")).toHaveLength(0);
  });

  it("shows a taken repository (409) and server 422s next to their fields", async () => {
    let attempt = 0;
    stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/integrations/github/repositories": NOT_CONNECTED,
      "GET /api/v1/applications": page(APPS),
      "POST /api/v1/applications": () =>
        ++attempt === 1
          ? errorReply(
              409,
              "repository_already_registered",
              "Another application in this workspace already uses this repository.",
            )
          : errorReply(422, "validation_error", "The request is invalid.", {
              errors: [{ loc: ["body", "name"], msg: "Name is reserved", type: "value_error" }],
            }),
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await user.click(await screen.findByRole("button", { name: "New application" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Name"), "Again");
    await user.type(within(dialog).getByLabelText("Repository owner"), "acme");
    await user.type(within(dialog).getByLabelText("Repository name"), "taskflow");
    const submit = within(dialog).getByRole("button", { name: "Create application" });

    await user.click(submit);
    const repoName = within(dialog).getByLabelText("Repository name");
    await waitFor(() => expect(repoName.getAttribute("aria-invalid")).toBe("true"));
    expect(within(dialog).getByText(/already uses this repository/)).toBeTruthy();

    await user.click(submit);
    expect(await within(dialog).findByText("Name is reserved")).toBeTruthy();
    expect(within(dialog).getByLabelText("Name").getAttribute("aria-invalid")).toBe("true");
    expect(routerPush).not.toHaveBeenCalled();
  });

  it("archives after confirmation and refreshes the list", async () => {
    let archived = false;
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/applications": () => page(archived ? [APPS[1]] : APPS),
      "POST /api/v1/applications/a1/archive": () => {
        archived = true;
        return { status: 200, body: application({ status: "archived" }) };
      },
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await screen.findByRole("link", { name: "TaskFlow" });
    await user.click(screen.getByRole("button", { name: "Archive TaskFlow" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(requestsTo(fetchMock, "POST /api/v1/applications/a1/archive")).toHaveLength(0);

    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: "TaskFlow" })).toBeNull());
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("keeps the dialog open with the reason when archiving is refused (403)", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("developer"),
      "GET /api/v1/applications": page(APPS),
      "POST /api/v1/applications/a1/archive": errorReply(403, "forbidden"),
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await screen.findByRole("link", { name: "TaskFlow" });
    await user.click(screen.getByRole("button", { name: "Archive TaskFlow" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));

    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toContain("doesn't allow archiving applications");
  });
});

describe("CreateApplicationDialog repository picker", () => {
  const REPOS = "GET /api/v1/integrations/github/repositories";

  async function openDialog(role: "admin" | "developer", routes: Parameters<typeof stubApi>[0]) {
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply(role),
      "GET /api/v1/applications": page(APPS),
      "GET /api/v1/integrations": { status: 200, body: [INTEGRATION] },
      ...routes,
    });
    const user = userEvent.setup();
    renderWithClient(<ApplicationsList />);
    await user.click(await screen.findByRole("button", { name: "New application" }));
    const dialog = await screen.findByRole("dialog");
    return { fetchMock, user, dialog };
  }

  it("creates from a picked repository with its id, owner, name and branch", async () => {
    const { fetchMock, user, dialog } = await openDialog("developer", {
      [REPOS]: repoPage([
        repo(),
        repo({ github_repository_id: 502, full_name: "acme/api", name: "api" }),
      ]),
      "POST /api/v1/applications": {
        status: 201,
        body: application({ id: "a9", name: "Shop" }),
      },
    });
    await user.type(within(dialog).getByLabelText("Name"), "Shop");
    await user.type(await within(dialog).findByLabelText("Search repositories"), "SHOP");
    expect(within(dialog).queryByText("acme/api")).toBeNull();
    await user.click(await within(dialog).findByRole("button", { name: /acme\/shop/ }));
    expect(within(dialog).getByText("Private")).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));

    await waitFor(() => expect(routerPush).toHaveBeenCalledWith("/applications/a9"));
    const [request] = requestsTo(fetchMock, "POST /api/v1/applications");
    expect(await request.json()).toMatchObject({
      repository_owner: "acme",
      repository_name: "shop",
      default_branch: "develop",
      repository_id: 501,
    });
  });

  it("asks to pick a repository before creating", async () => {
    const { fetchMock, user, dialog } = await openDialog("admin", { [REPOS]: repoPage([repo()]) });
    await user.type(within(dialog).getByLabelText("Name"), "Shop");
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));
    expect(await within(dialog).findByText(/Pick a repository, or enter it manually/)).toBeTruthy();
    expect(requestsTo(fetchMock, "POST /api/v1/applications")).toHaveLength(0);
  });

  it("disables archived and already used repositories with the reason", async () => {
    const { dialog } = await openDialog("admin", {
      [REPOS]: repoPage([
        repo({ github_repository_id: 1, full_name: "acme/old", archived: true }),
        repo({ github_repository_id: 2, full_name: "acme/bound", application_id: "a1" }),
        repo({ github_repository_id: 3, full_name: "acme/free" }),
      ]),
    });
    const old = await within(dialog).findByRole("button", { name: /acme\/old/ });
    expect((old as HTMLButtonElement).disabled).toBe(true);
    expect(within(dialog).getByText("Archived on GitHub")).toBeTruthy();
    const bound = within(dialog).getByRole("button", { name: /acme\/bound/ });
    expect((bound as HTMLButtonElement).disabled).toBe(true);
    expect(within(dialog).getByText("Already used by an application")).toBeTruthy();
    const free = within(dialog).getByRole("button", { name: /acme\/free/ });
    expect((free as HTMLButtonElement).disabled).toBe(false);
  });

  it("falls back to typing when the list is empty, and says what to do", async () => {
    const { dialog } = await openDialog("admin", { [REPOS]: repoPage([]) });
    expect(await within(dialog).findByText(/No repositories granted/)).toBeTruthy();
    expect((within(dialog).getByLabelText("Repository owner") as HTMLInputElement).readOnly).toBe(
      false,
    );
    const manage = within(dialog).getByRole("link", { name: /Manage repository access on GitHub/ });
    expect(manage.getAttribute("href")).toBe("https://github.com/settings/installations/4242");
  });

  it("falls back to typing, and still creates, when the list fails", async () => {
    const { fetchMock, user, dialog } = await openDialog("developer", {
      [REPOS]: errorReply(400, "bad_request", "Nope."),
      "POST /api/v1/applications": { status: 201, body: application({ id: "a9" }) },
    });
    expect(await within(dialog).findByText(/list couldn't be loaded/)).toBeTruthy();
    await user.type(within(dialog).getByLabelText("Name"), "Shop");
    await user.type(within(dialog).getByLabelText("Repository owner"), "acme");
    await user.type(within(dialog).getByLabelText("Repository name"), "shop");
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));
    await waitFor(() => expect(routerPush).toHaveBeenCalledWith("/applications/a9"));
    const [request] = requestsTo(fetchMock, "POST /api/v1/applications");
    const body = await request.json();
    expect(body).toMatchObject({ repository_owner: "acme", repository_name: "shop" });
    expect(body).not.toHaveProperty("repository_id");
  });

  it("Enter manually sends the typed fields without a repository id", async () => {
    const { fetchMock, user, dialog } = await openDialog("admin", {
      [REPOS]: repoPage([repo()]),
      "POST /api/v1/applications": { status: 201, body: application({ id: "a9" }) },
    });
    await user.click(await within(dialog).findByRole("button", { name: "Enter manually" }));
    await user.type(within(dialog).getByLabelText("Name"), "Shop");
    await user.type(within(dialog).getByLabelText("Repository owner"), "other");
    await user.type(within(dialog).getByLabelText("Repository name"), "thing");
    await user.click(within(dialog).getByRole("button", { name: "Create application" }));
    await waitFor(() => expect(routerPush).toHaveBeenCalled());
    const [request] = requestsTo(fetchMock, "POST /api/v1/applications");
    const body = await request.json();
    expect(body).toMatchObject({ repository_owner: "other", repository_name: "thing" });
    expect(body).not.toHaveProperty("repository_id");
  });

  it("links an Admin to Settings when GitHub isn't connected", async () => {
    const { dialog } = await openDialog("admin", { [REPOS]: NOT_CONNECTED });
    const link = await within(dialog).findByRole("link", { name: /Connect GitHub in Settings/ });
    expect(link.getAttribute("href")).toBe("/settings/github");
  });

  it("tells a Developer to ask an Admin when GitHub isn't connected", async () => {
    const { dialog } = await openDialog("developer", { [REPOS]: NOT_CONNECTED });
    expect(await within(dialog).findByText(/Ask an Admin to connect GitHub/)).toBeTruthy();
    expect(within(dialog).queryByRole("link", { name: /Connect GitHub/ })).toBeNull();
    expect(within(dialog).queryByRole("link", { name: /Manage repository access/ })).toBeNull();
  });

  it("hides the manage link from a Developer", async () => {
    const { dialog } = await openDialog("developer", { [REPOS]: repoPage([repo()]) });
    await within(dialog).findByRole("button", { name: /acme\/shop/ });
    expect(within(dialog).queryByRole("link", { name: /Manage repository access/ })).toBeNull();
  });

  it("keeps the list and shows an error when the refresh fails", async () => {
    const { user, dialog } = await openDialog("admin", {
      [REPOS]: repoPage([repo()]),
      "POST /api/v1/integrations/github/repositories/refresh": errorReply(500, "boom", "Down."),
    });
    await within(dialog).findByRole("button", { name: /acme\/shop/ });
    await user.click(within(dialog).getByRole("button", { name: "Refresh" }));
    expect(await within(dialog).findByText(/refresh couldn't be started/)).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: /acme\/shop/ })).toBeTruthy();
  });

  it("reads every page, so a repository past the first 100 is searchable", async () => {
    const all = Array.from({ length: 150 }, (_, i) =>
      repo({ github_repository_id: 1000 + i, full_name: `acme/r${i}`, name: `r${i}` }),
    );
    const { fetchMock, user, dialog } = await openDialog("admin", {
      [REPOS]: (request) => {
        const n = Number(new URL(request.url).searchParams.get("page") ?? "1");
        const items = all.slice((n - 1) * 100, n * 100);
        return { status: 200, body: { items, page: n, page_size: 100, total: 150 } };
      },
    });
    await user.type(await within(dialog).findByLabelText("Search repositories"), "r140");
    expect(await within(dialog).findByRole("button", { name: /acme\/r140/ })).toBeTruthy();
    expect(requestsTo(fetchMock, REPOS)).toHaveLength(2);
    expect(within(dialog).queryByText(/Showing the first/)).toBeNull();
  });

  it("says when the list is cut at the page cap", async () => {
    const { dialog } = await openDialog("admin", {
      [REPOS]: (request) => {
        const n = Number(new URL(request.url).searchParams.get("page") ?? "1");
        const items = Array.from({ length: 100 }, (_, i) =>
          repo({ github_repository_id: n * 1000 + i, full_name: `acme/p${n}-${i}` }),
        );
        return { status: 200, body: { items, page: n, page_size: 100, total: 5000 } };
      },
    });
    expect(await within(dialog).findByText(/Showing the first 1000 of 5000/)).toBeTruthy();
  });

  it("keeps typed manual entry when a Refresh brings repositories", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let refreshed = false;
    const { user, dialog } = await openDialog("admin", {
      [REPOS]: () => repoPage(refreshed ? [repo()] : []),
      "POST /api/v1/integrations/github/repositories/refresh": () => {
        refreshed = true;
        return { status: 202, body: { queued: true } };
      },
    });
    await within(dialog).findByText(/No repositories granted/);
    await user.type(within(dialog).getByLabelText("Repository owner"), "typed");
    await user.click(within(dialog).getByRole("button", { name: "Refresh" }));
    await act(() => vi.advanceTimersByTimeAsync(4000));
    expect(await within(dialog).findByRole("button", { name: "Choose from GitHub" })).toBeTruthy();
    const owner = within(dialog).getByLabelText("Repository owner") as HTMLInputElement;
    expect(owner.readOnly).toBe(false);
    expect(owner.value).toBe("typed");
  });

  it("ends an empty refresh in the empty state, without an error", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { user, dialog } = await openDialog("admin", {
      [REPOS]: repoPage([]),
      "POST /api/v1/integrations/github/repositories/refresh": {
        status: 202,
        body: { queued: true },
      },
    });
    await within(dialog).findByText(/No repositories granted/);
    await user.click(within(dialog).getByRole("button", { name: "Refresh" }));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    const button = await within(dialog).findByRole("button", { name: "Refresh" });
    expect((button as HTMLButtonElement).disabled).toBe(false);
    expect(within(dialog).queryByText(/didn't finish in time/)).toBeNull();
    expect(within(dialog).getByText(/No repositories granted/)).toBeTruthy();
  });
});

describe("ApplicationDetails", () => {
  it("shows the application and its environments in promotion order", async () => {
    params = { applicationId: "a1" };
    stubApi({
      "GET /api/v1/auth/me": meReply("viewer"),
      "GET /api/v1/applications/a1": { status: 200, body: application() },
      "GET /api/v1/applications/a1/environments": {
        status: 200,
        body: [
          environment(),
          environment({ id: "e-dev", environment_type: "development", health_status: "healthy" }),
          environment({ id: "e-stg", environment_type: "staging", health_status: "unhealthy" }),
        ],
      },
      "GET /api/v1/environments/e-prod/health-checks": { status: 200, body: [] },
      "GET /api/v1/environments/e-dev/health-checks": { status: 200, body: [] },
      "GET /api/v1/environments/e-stg/health-checks": { status: 200, body: [] },
    });
    renderWithClient(<ApplicationDetails />);

    expect(await screen.findByRole("heading", { level: 1, name: /TaskFlow/ })).toBeTruthy();
    const headings = await screen.findAllByRole("heading", { level: 3 });
    expect(headings.map((h) => h.textContent)).toEqual([
      "DevelopmentHealth: Healthy",
      "StagingHealth: Unhealthy",
      "ProductionHealth: Unknown",
    ]);
    // A Viewer gets no archive control.
    expect(screen.queryByRole("button", { name: /archive/i })).toBeNull();
  });

  it("shows the not-found state for an unknown or foreign application (404)", async () => {
    params = { applicationId: "nope" };
    stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/applications/nope": errorReply(404, "not_found", "Not found."),
    });
    renderWithClient(<ApplicationDetails />);
    expect(await screen.findByRole("link", { name: /back to dashboard/i })).toBeTruthy();
    expect(screen.queryByRole("tablist")).toBeNull();
  });
});
