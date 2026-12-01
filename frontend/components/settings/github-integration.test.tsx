// @vitest-environment jsdom
import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GitHubIntegrationSettings } from "@/components/settings/github-integration";
import {
  claimInstallState,
  installLinkWithState,
  type Integration,
  parseSetupParams,
} from "@/services/integrations";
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
  sessionStorage.clear();
});

/** GitHub's redirect after an install this tab started (its state matches). */
function returnFromInstall(query: string) {
  const state = new URL(installLinkWithState(INSTALL_URL)).searchParams.get("state");
  search = new URLSearchParams(`${query}&state=${state}`);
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

const APPS = {
  status: 200,
  body: {
    items: [
      {
        id: "a1",
        name: "TaskFlow",
        description: "",
        repository_owner: "Acme",
        repository_name: "taskflow",
        repository_id: 42,
        default_branch: "main",
        ci_workflow_path: ".github/workflows/ci.yml",
        deploy_workflow_path: ".github/workflows/deploy.yml",
        status: "active",
        archived_at: null,
        created_at: "2026-11-27T09:00:00Z",
        updated_at: "2026-11-27T09:00:00Z",
      },
    ],
    total: 1,
    page: 1,
    page_size: 100,
  },
};

const INSTALL_URL = "https://github.com/apps/releaseguard-dev/installations/new";

function adminRoutes(integrations: Integration[], extra = {}) {
  return {
    "GET /api/v1/auth/me": meReply("admin"),
    "GET /api/v1/integrations": { status: 200, body: integrations },
    "GET /api/v1/integrations/github/install-url": { status: 200, body: { url: INSTALL_URL } },
    "GET /api/v1/applications": APPS,
    ...extra,
  };
}

describe("parseSetupParams", () => {
  it("accepts GitHub's redirect", () => {
    expect(parseSetupParams("4242", "install")).toEqual({
      installation_id: 4242,
      setup_action: "install",
    });
    expect(parseSetupParams("4242", null)?.setup_action).toBe("install");
  });

  it.each([
    [null, "install"],
    ["", "install"],
    ["0", "install"],
    ["12a", "install"],
    ["1".repeat(16), "install"],
    ["4242", "request"],
  ])("refuses %j / %j", (id, action) => {
    expect(parseSetupParams(id, action)).toBeNull();
  });
});

describe("install state", () => {
  it("puts a fresh state on the install link and accepts it back once", () => {
    const link = new URL(installLinkWithState(INSTALL_URL));
    const state = link.searchParams.get("state");
    expect(link.origin + link.pathname).toBe(INSTALL_URL);
    expect(state).toMatch(/^[0-9a-f-]{36}$/);
    expect(claimInstallState(state)).toBe(true);
    expect(claimInstallState(state)).toBe(false);
  });

  it("refuses a state this tab didn't make", () => {
    installLinkWithState(INSTALL_URL);
    expect(claimInstallState("forged")).toBe(false);
    expect(claimInstallState(null)).toBe(false);
  });
});

describe("GitHubIntegrationSettings", () => {
  it.each(["developer", "reviewer", "viewer"] as const)(
    "shows permission denied to a %s and loads nothing",
    async (role) => {
      search = new URLSearchParams("installation_id=4242&setup_action=install");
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
    const repo = await screen.findByRole("link", { name: "Acme/taskflow" });
    expect(repo.getAttribute("href")).toBe("/applications/a1");
  });

  it("offers Connect when nothing is linked (a disconnected one is history)", async () => {
    stubApi(adminRoutes([{ ...ACTIVE, status: "disconnected" }]));
    renderWithClient(<GitHubIntegrationSettings />);

    expect(await screen.findByRole("button", { name: /connect github/i })).toBeTruthy();
    expect(screen.getByText("Not connected")).toBeTruthy();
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

  it("links an install this tab started, once, then drops it from the URL", async () => {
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
    expect(await posts[0].json()).toEqual({ installation_id: 4242, setup_action: "install" });
  });

  it.each([
    ["without a state", "installation_id=4242"],
    ["with a forged state", "installation_id=4242&state=forged"],
  ])("asks before linking an installation from a link %s", async (_, query) => {
    installLinkWithState(INSTALL_URL); // an install was started, but not this one
    search = new URLSearchParams(query);
    const fetchMock = stubApi(
      adminRoutes([], {
        "POST /api/v1/integrations/github/callback": { status: 202, body: ACTIVE },
      }),
    );
    renderWithClient(<GitHubIntegrationSettings />);

    const confirm = await screen.findByRole("button", { name: "Link installation 4242" });
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(0);

    await userEvent.setup().click(confirm);
    await waitFor(() =>
      expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(1),
    );
    expect(replace).toHaveBeenCalledWith("/settings/github");
  });

  it("ignores an unconfirmed installation on request", async () => {
    search = new URLSearchParams("installation_id=4242");
    const fetchMock = stubApi(adminRoutes([]));
    renderWithClient(<GitHubIntegrationSettings />);

    await userEvent.setup().click(await screen.findByRole("button", { name: "Ignore" }));

    expect(replace).toHaveBeenCalledWith("/settings/github");
    expect(requestsTo(fetchMock, "POST /api/v1/integrations/github/callback")).toHaveLength(0);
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
