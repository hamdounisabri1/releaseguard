// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  errorReply,
  meReply,
  renderWithClient,
  requestsTo,
  type Routes,
  stubApi,
} from "@/test-utils/api-stub";

import { MembersSettings } from "./members-settings";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

const ME = "GET /api/v1/auth/me";
const LIST = "GET /api/v1/workspace/members";
const INVITE = "POST /api/v1/workspace/members";
const PATCH = "PATCH /api/v1/workspace/members/u2";
const DELETE = "DELETE /api/v1/workspace/members/u2";
const LINK = "http://localhost:3000/invite#tok-123";

const admin = {
  id: "u1",
  email: "admin@acme.test",
  display_name: "Ada",
  role: "admin",
  joined_at: "2026-12-01T10:00:00Z",
};
const rae = {
  id: "u2",
  email: "rae@acme.test",
  display_name: "Rae",
  role: "reviewer",
  joined_at: "2026-12-02T10:00:00Z",
};

const page = (items: unknown[], total = items.length) => ({
  status: 200,
  body: { items, total, page: 1, page_size: 100 },
});

function setup(routes: Routes = {}) {
  const api = stubApi({ [ME]: meReply("admin"), [LIST]: page([admin, rae]), ...routes });
  renderWithClient(<MembersSettings />);
  return api;
}

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

async function invite(email: string) {
  await screen.findByText("rae@acme.test");
  click("Invite member");
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  click("Create invite link");
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MembersSettings", () => {
  it("lists members with their roles and marks your own row", async () => {
    setup();
    const own = (await screen.findByText("Ada")).closest("tr")!;
    expect(within(own).getByText("You")).toBeTruthy();
    expect(within(own).getByText("Admin")).toBeTruthy();
    const other = screen.getByText("rae@acme.test").closest("tr")!;
    expect(within(other).getByText("Reviewer")).toBeTruthy();
    expect(within(other).queryByText("You")).toBeNull();
  });

  it("shows the hint when you are the only member, and the cap when there are more", async () => {
    setup({ [LIST]: page([admin]) });
    expect(await screen.findByText(/You are the only member/)).toBeTruthy();
    cleanup();
    setup({ [LIST]: page([admin, rae], 130) });
    expect(await screen.findByText("Showing the first 2 of 130 members.")).toBeTruthy();
  });

  it("invites with the Developer role by default and shows the link only once", async () => {
    const api = setup({
      [INVITE]: {
        status: 201,
        body: {
          id: "i1",
          email: "new@acme.test",
          role: "developer",
          expires_at: "2027-01-04T10:00:00Z",
          invite_url: LINK,
        },
      },
    });
    await invite("new@acme.test");
    const link = await screen.findByLabelText("Invite link for a Developer");
    expect(link.getAttribute("value")).toBe(LINK);
    expect(link.hasAttribute("readonly")).toBe(true);
    expect(screen.getByText("This link is shown only once.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy();
    expect(await requestsTo(api, INVITE)[0].clone().json()).toEqual({
      email: "new@acme.test",
      role: "developer",
    });

    click("Close");
    click("Invite member");
    expect(screen.queryByDisplayValue(LINK)).toBeNull();
    expect(screen.getByLabelText("Email").getAttribute("value")).toBe("");
  });

  it("puts already_member on the email field", async () => {
    setup({ [INVITE]: errorReply(409, "already_member", "This email can't be invited.") });
    await invite("rae@acme.test");
    expect((await screen.findByRole("alert")).textContent).toBe("This email can't be invited.");
    expect(screen.getByLabelText("Email").getAttribute("aria-invalid")).toBe("true");
  });

  it("changes a role only on Save", async () => {
    const api = setup({ [PATCH]: { status: 200, body: { ...rae, role: "viewer" } } });
    await screen.findByText("rae@acme.test");
    click("Change role of Rae");
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "viewer" } });
    expect(requestsTo(api, PATCH)).toHaveLength(0);
    click("Save");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await requestsTo(api, PATCH)[0].clone().json()).toEqual({ role: "viewer" });
    await waitFor(() => expect(requestsTo(api, LIST)).toHaveLength(2));
  });

  it("refreshes who you are after changing your own role", async () => {
    const own = "PATCH /api/v1/workspace/members/u1";
    const api = setup({ [own]: { status: 200, body: { ...admin, role: "viewer" } } });
    await screen.findByText("rae@acme.test");
    click("Change role of Ada");
    expect(screen.getByRole("dialog").textContent).toContain("you lose Admin access");
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "viewer" } });
    click("Save");
    await waitFor(() => expect(requestsTo(api, ME).length).toBeGreaterThan(1));
  });

  it("removes a member only after confirmation", async () => {
    const api = setup({ [DELETE]: { status: 204 } });
    await screen.findByText("rae@acme.test");
    click("Remove Rae");
    expect(requestsTo(api, DELETE)).toHaveLength(0);
    click("Remove member");
    await waitFor(() => expect(requestsTo(api, DELETE)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });

  it("keeps the dialog open with the last_admin message", async () => {
    setup({ [DELETE]: errorReply(409, "last_admin", "The workspace needs an Admin.") });
    await screen.findByText("rae@acme.test");
    click("Remove Rae");
    click("Remove member");
    expect((await screen.findByRole("alert")).textContent).toContain("needs an Admin");
    expect(screen.getByRole("alertdialog")).toBeTruthy();
  });

  it("shows a 403 that happens mid-session in the dialog", async () => {
    setup({ [PATCH]: errorReply(403, "forbidden") });
    await screen.findByText("rae@acme.test");
    click("Change role of Rae");
    click("Save");
    expect((await screen.findByRole("alert")).textContent).toContain("doesn't allow");
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("denies a Viewer without asking for the members", async () => {
    const api = setup({ [ME]: meReply("viewer") });
    expect(await screen.findByText("You don't have access")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Invite member" })).toBeNull();
    expect(requestsTo(api, LIST)).toHaveLength(0);
  });

  it("shows permission denied when the list answers 403", async () => {
    setup({ [LIST]: errorReply(403, "forbidden") });
    expect(await screen.findByText("You don't have access")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Invite member" })).toBeNull();
  });

  it("shows loading, then an error that can be retried", async () => {
    let broken = true;
    setup({
      [LIST]: () => (broken ? errorReply(500, "internal_error") : page([admin, rae])),
    });
    expect(screen.getByText("Loading members…")).toBeTruthy();
    // A 5xx is retried twice with a backoff before the error shows.
    const retry = await screen.findByRole("button", { name: "Try again" }, { timeout: 8000 });
    broken = false;
    fireEvent.click(retry);
    expect(await screen.findByText("rae@acme.test")).toBeTruthy();
  }, 15_000);
});
