// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApprovalsInbox } from "@/components/approvals/approvals-inbox";
import { formatDateTime, formatDateTimeZone } from "@/lib/format";
import type { ApprovalItem } from "@/services/approvals";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(cleanup);

const DID = "22222222-2222-4222-8222-222222222222";
const DECIDE = `POST /api/v1/deployments/${DID}/decisions`;

function item(over: Partial<ApprovalItem> = {}): ApprovalItem {
  return {
    application_id: "a1",
    application_name: "TaskFlow",
    approval_expires_at: "2999-01-01T00:00:00Z",
    approvals: 0,
    commit_sha: "abcdef0123456789abcdef0123456789abcdef01",
    created_at: "2026-12-01T09:00:00Z",
    deployment_id: DID,
    environment_id: "e1",
    environment_type: "production",
    image_digest: "sha256:" + "a".repeat(64),
    min_approvals: 1,
    promotion: {
      deployment_id: "33333333-3333-4333-8333-333333333333",
      environment_id: "e0",
      finished_at: "2026-12-01T08:00:00Z",
    },
    reason: "Ship it",
    release_id: "r1",
    release_version: "v1.2.0",
    requested_by: "u2",
    requested_by_name: "Dana Developer",
    ...over,
  } as ApprovalItem;
}

const page = (items: ApprovalItem[]) => ({
  status: 200,
  body: { items, total: items.length, page: 1, page_size: 100 },
});

const result = {
  status: 200,
  body: { decision: {}, deployment: { status: "queued" } },
};

describe("ApprovalsInbox", () => {
  it("shows the evidence and refetches after Approve", async () => {
    let decided = false;
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("reviewer"),
      "GET /api/v1/approvals": () => page(decided ? [] : [item()]),
      [DECIDE]: () => {
        decided = true;
        return result;
      },
    });
    renderWithClient(<ApprovalsInbox />);
    expect(await screen.findByText("(abcdef0123456789abcdef0123456789abcdef01)")).toBeTruthy();
    expect(screen.getByText("sha256:" + "a".repeat(64))).toBeTruthy();
    expect(screen.getByText(/Succeeded/)).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await screen.findByText("No requests waiting");
    expect(await requestsTo(fetchMock, DECIDE)[0].json()).toEqual({
      decision: "approve",
      comment: null,
    });
  });

  it("sends the comment on Reject", async () => {
    const fetchMock = stubApi({
      "GET /api/v1/auth/me": meReply("admin"),
      "GET /api/v1/approvals": page([item({ promotion: null })]),
      [DECIDE]: result,
    });
    renderWithClient(<ApprovalsInbox />);
    expect(await screen.findByText("No promotion rule")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Comment"), { target: { value: "Not now" } });
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(requestsTo(fetchMock, DECIDE)).toHaveLength(1));
    expect(await requestsTo(fetchMock, DECIDE)[0].json()).toEqual({
      decision: "reject",
      comment: "Not now",
    });
  });

  it.each(["developer", "viewer"] as const)("hides the buttons from a %s", async (role) => {
    stubApi({
      "GET /api/v1/auth/me": meReply(role),
      "GET /api/v1/approvals": page([item()]),
    });
    renderWithClient(<ApprovalsInbox />);
    await screen.findByText("v1.2.0");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Reject" })).toBeNull();
  });

  it("shows a 403 from the decision as an alert", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("reviewer"),
      "GET /api/v1/approvals": page([item()]),
      [DECIDE]: errorReply(403, "self_approval_blocked", "You can't approve your own request."),
    });
    renderWithClient(<ApprovalsInbox />);
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect((await screen.findByRole("alert")).textContent).toContain("own request");
  });

  it("shows the expiry in local time with its zone", async () => {
    const expiry = "2999-01-01T00:00:00Z";
    stubApi({
      "GET /api/v1/auth/me": meReply("viewer"),
      "GET /api/v1/approvals": page([item({ approval_expires_at: expiry })]),
    });
    renderWithClient(<ApprovalsInbox />);
    const time = await screen.findByText(formatDateTimeZone(expiry));
    expect(time.getAttribute("datetime")).toBe(expiry);
    expect(screen.queryByText(formatDateTime(expiry))).toBeNull();
  });

  it("marks a request past its expiry as Expired, without buttons", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("reviewer"),
      "GET /api/v1/approvals": page([item({ approval_expires_at: "2020-01-01T00:00:00Z" })]),
    });
    renderWithClient(<ApprovalsInbox />);
    expect(await screen.findByText("Expired")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("locks the card as Stale on 409 approval_stale", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("reviewer"),
      "GET /api/v1/approvals": page([item()]),
      [DECIDE]: errorReply(409, "approval_stale"),
    });
    renderWithClient(<ApprovalsInbox />);
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Stale: request it again")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("puts 422 comment_required on the comment", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("reviewer"),
      "GET /api/v1/approvals": page([item()]),
      [DECIDE]: errorReply(422, "comment_required"),
    });
    renderWithClient(<ApprovalsInbox />);
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    expect(await screen.findByText("A comment is required for this decision.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the empty state", async () => {
    stubApi({ "GET /api/v1/auth/me": meReply("viewer"), "GET /api/v1/approvals": page([]) });
    renderWithClient(<ApprovalsInbox />);
    expect(await screen.findByText("No requests waiting")).toBeTruthy();
  });

  it("shows the error state", async () => {
    stubApi({
      "GET /api/v1/auth/me": meReply("viewer"),
      "GET /api/v1/approvals": errorReply(400, "bad_request", "Nope."),
    });
    renderWithClient(<ApprovalsInbox />);
    expect(await screen.findByRole("alert")).toBeTruthy();
  });
});
