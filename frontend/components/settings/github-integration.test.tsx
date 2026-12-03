// @vitest-environment jsdom
import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GitHubIntegrationSettings } from "@/components/settings/github-integration";
import { type Integration, parseCallbackParams } from "@/services/integrations";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const replace = vi.fn();
let search = new URLSearchParams();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace }),
  useSearchParams: () => search,
}));

afterEach(() => {
  cleanup();
  replace.mockClear();
  search = new URLSearchParams();
  vi.unstubAllGlobals();
});

const STATE = "s".repeat(43);
const CODE = "a1b2c3d4e5f6a7b8c9d0";

/** GitHub's redirect after an install, with the OAuth code and the state. */
function returnFromInstall(query: string) {
  search = new URLSearchParams(`${query}&code=${CODE}&state=${STATE}`);
}

const ACTIVE: Integration = {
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

function repo(overrides: Record<string, unknown> = {}) {
  return {
    github_repository_id: 42,
    owner: "acme",
    name: "taskflow",
    full_name: "acme/taskflow",
    private: true,
    archived: false,
    default_branch: "main",
    application_id: "a1",
    synced_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

function repositories(items: unknown[]) {
  return { status: 200, body: { items, page: 1, page_size: 100, total: items.length } };
}

const INSTALL_URL = "https://github.com/apps/releaseguard-dev/installations/new";

function adminRoutes(integrations: Integration[], extra = {}) {
  return {
    "GET /api/v1/auth/me": meReply("admin"),
    "GET /api/v1/integrations": { status: 200, body: integrations },
    "GET /api/v1/integrations/github/install-url": { status: 200, body: { url: INSTALL_URL } },
    "GET /api/v1/integrations/github/repositories": repositories([
      repo(),
      repo({
        github_repository_id: 43,
        name: "docs",
        full_name: "acme/docs",
        private: false,
        application_id: null,
      }),
    ]),
    ...extra,
  };
}

function parse(query: string) {
  return parseCallbackParams(new URLSearchParams(query));
}

describe("parseCallbackParams", () => {
  it("accepts GitHub's redirect with the OAuth code and state", () => {
    expect(parse(`installation_id=4242&setup_action=install&code=${CODE}&state=${STATE}`)).toEqual({
      kind: "ready",
      body: { installation_id: 4242, setup_action: "install", code: CODE, state: STATE },
    });
    const noAction = parse(`installation_id=4242&code=${CODE}&state=${STATE}`);
    expect(noAction.kind === "ready" && noAction.body.setup_action).toBe("install");
  });

  it("ignores a page load without an installation", () => {
    expect(parse("").kind).toBe("none");
  });

  it("recognizes GitHub's redirect after a change made there", () => {
    expect(parse("installation_id=4242&setup_action=update")).toEqual({ kind: "update" });
  });

  it.each([
    "installation_id=4242",
    "installation_id=4242&setup_action=install",
    `installation_id=4242&setup_action=update&code=${CODE}`,
    `installation_id=4242&code=${CODE}`,
    `installation_id=4242&state=${STATE}`,
  ])("won't post a link without both the code and the state: %s", (query) => {
    expect(parse(query)).toEqual({ kind: "unverifiable", installationId: 4242 });
  });

  it.each([
    "installation_id=",
    "installation_id=0",
    "installation_id=12a",
    `installation_id=${"1".repeat(16)}`,
    "installation_id=4242&setup_action=request",
    `installation_id=4242&code=a%20b&state=${STATE}`,
    `installation_id=4242&code=${CODE}&state=short`,
  ])("refuses %s", (query) => {
    expect(parse(query).kind).toBe("malformed");
  });
});

describe("GitHubIntegrationSettings", () => {
  it.each(["developer", "reviewer", "viewer"] as const)(
    "shows permission denied to a %s and loads nothing",
    async (role) => {
      returnFromInstall("installation_id=4242&setup_action=install");
      const fetchMock = stubApi({ "GET /api/v1/auth/me": meReply(role) });
      renderWithClient(<GitHubIntegrationSettings />);

      expect(await screen.findByText("You don't have access")).toBeTruthy();
      expect(fetchMock.mock.calls).toHaveLength(1); // /auth/me only: no list, no callback
    },
  );

  it("shows the connected account, status and repositories", async () => {
    stubApi(adminRoutes([ACTIVE]));
    renderWithClient(<GitHubIntegrationSettings />);

    const title = await screen.findByRole("heading", { name: /GitHub App/ });
    expect(title.textContent).toContain("Connected");
    expect(screen.getByRole("link", { name: /acme/ }).getAttribute("href")).toBe(
      "https://github.com/acme",
    );
    expect(screen.getByText("4242")).toBeTruthy();
    expect(await screen.findByText("acme/taskflow")).toBeTruthy();
    expect(screen.getByText("Private")).toBeTruthy();
    const linked = screen.getByRole("link", { name: "Linked application" });
    expect(linked.getAttribute("href")).toBe("/applications/a1");
    expect(screen.getByText("acme/docs")).toBeTruthy();
    expect(screen.getByText("Not linked")).toBeTruthy();
  });

  it("says so when the installation grants no repositories", async () => {
    stubApi(
      adminRoutes([ACTIVE], {
        "GET /api/v1/integrations/github/repositories": repositories([]),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);
    expect(await screen.findByText(/No repositories granted/)).toBeTruthy();
  });

  it("shows an error with a retry when the repository list fails", async () => {
    stubApi(
      adminRoutes([ACTIVE], {
        "GET /api/v1/integrations/github/repositories": errorReply(400, "bad", "Nope."),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);
    expect(await screen.findByText(/repository list couldn't be loaded/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("offers Connect when nothing is linked (a disconnected one is history)", async () => {
    stubApi(adminRoutes([{ ...ACTIVE, status: "disconnected" }]));
    renderWithClient(<GitHubIntegrationSettings />);

    expect(await screen.findByRole("button", { name: /connect github/i })).toBeTruthy();
    expect(screen.getByText("Not connected")).toBeTruthy();
  });

  it("Connect asks the backend for a session-bound install link, then opens it", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const link = `${INSTALL_URL}?state=${STATE}`;
    const fetchMock = stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/install-state": {
          status: 201,
          body: { url: link, expires_at: "2026-12-01T10:10:00Z" },
        },
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    await userEvent.setup().click(await screen.findByRole("button", { name: /connect github/i }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith(link));
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/install-state")).toHaveLength(1);
  });

  it("says when Connect can't start", async () => {
    stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/install-state": errorReply(
          409,
          "github_app_not_configured",
          "The GitHub App isn't configured (GITHUB_APP_SLUG).",
        ),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    await userEvent.setup().click(await screen.findByRole("button", { name: /connect github/i }));

    expect((await screen.findByRole("alert")).textContent).toContain("isn't configured");
  });

  it("says when the install link can't be loaded instead of blaming the slug", async () => {
    stubApi(
      adminRoutes([], {
        "GET /api/v1/integrations/github/install-url": errorReply(500, "internal_error"),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    expect((await screen.findByRole("alert", {}, { timeout: 5000 })).textContent).toContain(
      "install link couldn't be loaded",
    );
    expect(screen.queryByText(/GITHUB_APP_SLUG/)).toBeNull();
  });

  it("links an install with its code and state, once, then drops them from the URL", async () => {
    returnFromInstall("installation_id=4242&setup_action=install");
    const fetchMock = stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/callback": {
          status: 202,
          body: { ...ACTIVE, status: "pending", account_login: null, connected_at: null },
        },
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/settings/github"));
    const posts = requestsTo(fetchMock, "POST /api/v1/integrations/github/callback");
    expect(posts).toHaveLength(1);
    expect(await posts[0].json()).toEqual({
      installation_id: 4242,
      setup_action: "install",
      code: CODE,
      state: STATE,
    });
  });

  it.each([
    ["without a code or state", "installation_id=4242"],
    ["without a state", `installation_id=4242&code=${CODE}`],
    ["without a code", `installation_id=4242&state=${STATE}`],
  ])("never posts an installation link %s", async (_, query) => {
    search = new URLSearchParams(query);
    const fetchMock = stubApi(adminRoutes([]));
    renderWithClient(<GitHubIntegrationSettings />);

    expect((await screen.findByRole("alert")).textContent).toContain(
      "didn't come from a Connect started here",
    );
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /link installation/i })).toBeNull();
  });

  it("quietly drops GitHub's redirect after an installation change made there", async () => {
    search = new URLSearchParams("installation_id=4242&setup_action=update");
    const fetchMock = stubApi(adminRoutes([ACTIVE]));
    renderWithClient(<GitHubIntegrationSettings />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/settings/github"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(0);
  });

  it("explains a refused state", async () => {
    returnFromInstall("installation_id=4242");
    stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/callback": errorReply(403, "invalid_install_state"),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("expired, was already used");
    expect(alert.textContent).not.toContain("role");
  });

  it("shows a malformed setup link and sends nothing", async () => {
    search = new URLSearchParams("installation_id=12a&setup_action=install");
    const fetchMock = stubApi(adminRoutes([]));
    renderWithClient(<GitHubIntegrationSettings />);

    expect((await screen.findByRole("alert")).textContent).toContain("isn't valid");
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(0);
  });

  it("shows a refused installation", async () => {
    returnFromInstall("installation_id=4242");
    stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/callback": errorReply(
          409,
          "installation_unavailable",
          "This installation is linked to another workspace.",
        ),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    expect((await screen.findByRole("alert")).textContent).toContain("linked to another workspace");
  });

  it("keeps the dialog open with an alert when disconnect is refused", async () => {
    stubApi(
      adminRoutes([ACTIVE], {
        "DELETE /api/v1/integrations/i1": errorReply(403, "forbidden"),
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Disconnect" }));
    const dialog = await screen.findByRole("alertdialog");
    const confirm = Array.from(dialog.querySelectorAll("button")).find(
      (button) => button.textContent === "Disconnect",
    );
    await user.click(confirm!);

    expect((await screen.findByRole("alert")).textContent).toContain("doesn't allow");
    expect(screen.getByRole("alertdialog")).toBeTruthy();
  });
});
