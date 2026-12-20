// @vitest-environment jsdom
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GitHubAppCallback, SetupWizard } from "@/components/setup/setup-wizard";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const submit = vi.fn();

afterEach(() => {
  cleanup();
  submit.mockReset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const STATE = "s".repeat(43);
const CODE = "a1b2c3d4e5f6a7b8c9d0";
const STATUS = "GET /api/v1/setup/status";
const SETUP = "POST /api/v1/setup";
const APP = "GET /api/v1/integrations/github/app";
const MANIFEST = "POST /api/v1/integrations/github/app/manifest";
const CALLBACK = "POST /api/v1/integrations/github/app/callback";

const OPEN = { status: 200, body: { setup_required: true } };
const NOW = "2026-12-20T10:00:00Z";

function appStatus(over: Record<string, unknown> = {}) {
  return { status: 200, body: { available: true, source: null, registration: null, ...over } };
}

function registration(status: string, extra: Record<string, unknown> = {}) {
  return { status, failure_reason: null, app_slug: null, updated_at: NOW, ...extra };
}

async function fillAndSubmit(user: ReturnType<typeof userEvent.setup>, token = "tok") {
  await user.type(await screen.findByLabelText("Setup token"), token);
  await user.type(screen.getByLabelText("Workspace name"), "Acme Corp");
  await user.type(screen.getByLabelText("Your name"), "Ada");
  await user.type(screen.getByLabelText("Admin email"), "ada@acme.test");
  await user.type(screen.getByLabelText("Admin password"), "correct horse battery");
  await user.click(screen.getByRole("button", { name: "Create workspace" }));
}

describe("SetupWizard", () => {
  it("shows a loading state, then the form with a slug derived from the name", async () => {
    stubApi({ [STATUS]: OPEN });
    renderWithClient(<SetupWizard />);
    expect(screen.getByRole("status").textContent).toContain("Checking setup");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Workspace name"), "Acme Corp!");
    expect((screen.getByLabelText("Workspace slug") as HTMLInputElement).value).toBe("acme-corp");
  });

  it("goes to the GitHub step when setup is already done (404)", async () => {
    stubApi({ [STATUS]: errorReply(404, "not_found"), [APP]: appStatus() });
    renderWithClient(<SetupWizard />);
    expect(await screen.findByRole("button", { name: "Create GitHub App" })).toBeTruthy();
  });

  it("shows a wrong token and keeps the other values", async () => {
    const fetchMock = stubApi({
      [STATUS]: OPEN,
      [SETUP]: errorReply(403, "invalid_setup_token"),
    });
    renderWithClient(<SetupWizard />);
    await fillAndSubmit(userEvent.setup());
    expect((await screen.findByRole("alert")).textContent).toContain("setup token is wrong");
    expect((screen.getByLabelText("Admin email") as HTMLInputElement).value).toBe("ada@acme.test");
    expect((screen.getByLabelText("Admin password") as HTMLInputElement).value).toBe("");
    expect(requestsTo(fetchMock, SETUP)).toHaveLength(1);
  });

  it("shows the backend's message on 429", async () => {
    stubApi({
      [STATUS]: OPEN,
      [SETUP]: errorReply(429, "too_many_attempts", "Too many attempts. Wait 60 seconds."),
    });
    renderWithClient(<SetupWizard />);
    await fillAndSubmit(userEvent.setup());
    expect((await screen.findByRole("alert")).textContent).toContain("Wait 60 seconds");
  });

  it("puts a 422 next to its field", async () => {
    stubApi({
      [STATUS]: OPEN,
      [SETUP]: errorReply(422, "validation_error", "Invalid.", {
        errors: [{ loc: ["body", "admin_email"], msg: "Not a usable email.", type: "x" }],
      }),
    });
    renderWithClient(<SetupWizard />);
    await fillAndSubmit(userEvent.setup());
    expect(await screen.findByText("Not a usable email.")).toBeTruthy();
  });

  it("moves to step 2 after the Admin is created", async () => {
    stubApi({
      [STATUS]: OPEN,
      [SETUP]: { status: 201, body: meReply("admin").body },
      [APP]: appStatus(),
    });
    renderWithClient(<SetupWizard />);
    await fillAndSubmit(userEvent.setup());
    expect(await screen.findByRole("button", { name: "Create GitHub App" })).toBeTruthy();
  });

  it("builds a top-level form post to GitHub with the manifest", async () => {
    vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(submit);
    stubApi({
      [STATUS]: errorReply(404, "not_found"),
      [APP]: appStatus(),
      [MANIFEST]: {
        status: 201,
        body: {
          manifest: { name: "ReleaseGuard" },
          state: STATE,
          post_url: "https://github.com/settings/apps/new",
          expires_at: NOW,
        },
      },
    });
    renderWithClient(<SetupWizard />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Create GitHub App" }));
    const form = (await screen.findByTestId("manifest-form")) as HTMLFormElement;
    expect(form.method).toBe("post");
    expect(form.getAttribute("action")).toBe(
      `https://github.com/settings/apps/new?state=${encodeURIComponent(STATE)}`,
    );
    const field = form.elements.namedItem("manifest") as HTMLInputElement;
    expect(JSON.parse(field.value)).toEqual({ name: "ReleaseGuard" });
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
  });

  it("sends an organization login and refuses an invalid one without a request", async () => {
    const fetchMock = stubApi({ [STATUS]: errorReply(404, "not_found"), [APP]: appStatus() });
    renderWithClient(<SetupWizard />);
    const user = userEvent.setup();
    await user.click(await screen.findByLabelText("An organization"));
    await user.type(screen.getByLabelText("Organization login"), "-bad");
    await user.click(screen.getByRole("button", { name: "Create GitHub App" }));
    expect(await screen.findByText("Enter the organization's GitHub login.")).toBeTruthy();
    expect(requestsTo(fetchMock, MANIFEST)).toHaveLength(0);
  });

  it("explains an App that is already configured", async () => {
    stubApi({
      [STATUS]: errorReply(404, "not_found"),
      [APP]: appStatus({ available: false, source: "env" }),
    });
    renderWithClient(<SetupWizard />);
    expect(await screen.findByText(/already configured \(env\)/)).toBeTruthy();
  });

  it("explains a missing SECRETS_ENCRYPTION_KEY", async () => {
    stubApi({
      [STATUS]: errorReply(404, "not_found"),
      [APP]: appStatus({ available: false, source: null }),
    });
    renderWithClient(<SetupWizard />);
    expect((await screen.findByRole("alert")).textContent).toContain("SECRETS_ENCRYPTION_KEY");
  });

  it("shows a 409 secrets_key_missing from the start call", async () => {
    stubApi({
      [STATUS]: errorReply(404, "not_found"),
      [APP]: appStatus(),
      [MANIFEST]: errorReply(409, "secrets_key_missing"),
    });
    renderWithClient(<SetupWizard />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Create GitHub App" }));
    expect((await screen.findByRole("alert")).textContent).toContain("SECRETS_ENCRYPTION_KEY");
  });

  it("shows a failed earlier attempt", async () => {
    stubApi({
      [STATUS]: errorReply(404, "not_found"),
      [APP]: appStatus({
        registration: registration("failed", { failure_reason: "conversion_failed" }),
      }),
    });
    renderWithClient(<SetupWizard />);
    expect((await screen.findByRole("alert")).textContent).toContain("didn't accept the code");
  });
});

describe("GitHubAppCallback", () => {
  const params = (query: string) => new URLSearchParams(query);

  it("posts once, then polls converting until succeeded", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    const fetchMock = stubApi({
      [CALLBACK]: { status: 202, body: registration("converting") },
      [APP]: () => {
        reads += 1;
        return appStatus({
          registration:
            reads < 2
              ? registration("converting")
              : registration("succeeded", { app_slug: "releaseguard-acme" }),
        });
      },
    });
    renderWithClient(<GitHubAppCallback params={params(`code=${CODE}&state=${STATE}`)} />);
    expect(await screen.findByText(/Saving its credentials/)).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });
    expect(await screen.findByText(/releaseguard-acme is ready/)).toBeTruthy();
    expect(requestsTo(fetchMock, CALLBACK)).toHaveLength(1);
    vi.useRealTimers();
  });

  it("shows code_expired from a failed registration", async () => {
    stubApi({
      [CALLBACK]: { status: 202, body: registration("converting") },
      [APP]: appStatus({
        registration: registration("failed", { failure_reason: "code_expired" }),
      }),
    });
    renderWithClient(<GitHubAppCallback params={params(`code=${CODE}&state=${STATE}`)} />);
    expect((await screen.findByRole("alert")).textContent).toContain("expired");
  });

  it("says to start again on 403 invalid_manifest_state", async () => {
    stubApi({ [CALLBACK]: errorReply(403, "invalid_manifest_state") });
    renderWithClient(<GitHubAppCallback params={params(`code=${CODE}&state=${STATE}`)} />);
    expect((await screen.findByRole("alert")).textContent).toContain("Start again");
  });

  it("shows an error and posts nothing when the code is missing", async () => {
    const fetchMock = stubApi({});
    renderWithClient(<GitHubAppCallback params={params(`state=${STATE}`)} />);
    expect((await screen.findByRole("alert")).textContent).toContain("needs the link GitHub");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
