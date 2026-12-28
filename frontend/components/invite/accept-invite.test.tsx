// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  errorReply,
  renderWithClient,
  requestsTo,
  type Routes,
  stubApi,
} from "@/test-utils/api-stub";

import { AcceptInvite, inviteToken } from "./accept-invite";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const ACCEPT = "POST /api/v1/invites/accept";
const LOGOUT = "POST /api/v1/auth/logout";
const PASSWORD = "correct horse battery";

function setup(routes: Routes = {}, hash = "#tok-123") {
  window.location.hash = hash;
  const api = stubApi(routes);
  renderWithClient(<AcceptInvite />);
  return api;
}

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

function submit(password = PASSWORD, confirm = password) {
  type("Your name", "Nia");
  type("Password", password);
  type("Confirm password", confirm);
  fireEvent.click(screen.getByRole("button", { name: "Create account" }));
}

afterEach(() => {
  cleanup();
  window.location.hash = "";
  vi.unstubAllGlobals();
});

describe("AcceptInvite", () => {
  it("creates the account and points to the sign-in page", async () => {
    const api = setup({ [ACCEPT]: { status: 200, body: { email: "nia@acme.test" } } });
    submit();
    expect(await screen.findByText("You can now sign in as nia@acme.test.")).toBeTruthy();
    expect(await requestsTo(api, ACCEPT)[0].clone().json()).toEqual({
      token: "tok-123",
      display_name: "Nia",
      password: PASSWORD,
    });
  });

  it("ends any open session before the sign-in page", async () => {
    const api = setup({
      [ACCEPT]: { status: 200, body: { email: "nia@acme.test" } },
      [LOGOUT]: { status: 204 },
    });
    submit();
    const signIn = await screen.findByRole("button", { name: "Sign in" });
    expect(requestsTo(api, LOGOUT)).toHaveLength(0);
    const replace = vi.fn();
    vi.stubGlobal("location", { ...window.location, replace });
    fireEvent.click(signIn);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(requestsTo(api, LOGOUT)).toHaveLength(1);
  });

  it("stays and says so when the open session can't be ended", async () => {
    setup({
      [ACCEPT]: { status: 200, body: { email: "nia@acme.test" } },
      [LOGOUT]: errorReply(500, "internal_error"),
    });
    submit();
    const signIn = await screen.findByRole("button", { name: "Sign in" });
    const replace = vi.fn();
    vi.stubGlobal("location", { ...window.location, replace });
    fireEvent.click(signIn);
    expect((await screen.findByRole("alert")).textContent).toContain("Couldn't open the sign-in");
    expect(replace).not.toHaveBeenCalled();
  });

  it("says an expired or used link needs a new one, and clears the passwords", async () => {
    setup({ [ACCEPT]: errorReply(403, "invalid_invite") });
    submit();
    expect((await screen.findByRole("alert")).textContent).toContain(
      "expired or was already used. Ask your Admin for a new one.",
    );
    expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");
    expect(screen.getByLabelText<HTMLInputElement>("Confirm password").value).toBe("");
  });

  it.each(["", "#", "#not a token"])("sends nothing for the hash %j", (hash) => {
    const api = setup({}, hash);
    expect(screen.getByText("This link is incomplete")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    expect(api).not.toHaveBeenCalled();
  });

  it("refuses a short password and a mismatch before sending", async () => {
    const api = setup();
    submit("short-one");
    expect(await screen.findByText("Use at least 12 characters.")).toBeTruthy();
    submit(PASSWORD, `${PASSWORD}!`);
    expect(await screen.findByText("The passwords don't match.")).toBeTruthy();
    expect(api).not.toHaveBeenCalled();
  });

  it("shows a 422 on its field", async () => {
    setup({
      [ACCEPT]: errorReply(422, "validation_error", "Invalid", {
        errors: [{ loc: ["body", "display_name"], msg: "Name is not allowed" }],
      }),
    });
    submit();
    expect(await screen.findByText("Name is not allowed")).toBeTruthy();
    expect(screen.getByLabelText("Your name").getAttribute("aria-invalid")).toBe("true");
  });

  it("keeps the form after a network failure", async () => {
    setup({
      [ACCEPT]: () => {
        throw new TypeError("Failed to fetch");
      },
    });
    submit();
    expect((await screen.findByRole("alert")).textContent).toContain("Couldn't reach ReleaseGuard");
    expect(screen.getByRole("button", { name: "Create account" })).toBeTruthy();
  });

  it("accepts only url-safe tokens", () => {
    expect(inviteToken("#aZ0_-")).toBe("aZ0_-");
    expect(inviteToken(`#${"a".repeat(201)}`)).toBe("");
    expect(inviteToken("#a/b")).toBe("");
  });
});
