// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AuditLogTable } from "@/components/audit/audit-log-table";
import { DeploymentApprovals } from "@/components/deployments/deployment-approvals";
import { makeQueryClient } from "@/lib/query-client";
import type { AuditLog } from "@/services/audit";
import { errorReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/audit",
  useSearchParams: () => new URLSearchParams(search),
}));

afterEach(() => {
  cleanup();
  search = "";
});

const DID = "22222222-2222-4222-8222-222222222222";
const UID = "33333333-3333-4333-8333-333333333333";

function log(id: string, over: Partial<AuditLog> = {}): AuditLog {
  return {
    id,
    action: "deployment.requested",
    actor_id: UID,
    actor_name: "Dana Developer",
    actor_type: "user",
    created_at: "2026-12-01T09:00:00Z",
    details: {},
    request_id: null,
    target_id: DID,
    target_type: "deployment",
    ...over,
  };
}

const page = (items: AuditLog[]) => ({
  status: 200,
  body: { items, total: items.length, page: 1, page_size: 20 },
});

describe("AuditLogTable", () => {
  it("renders rows, and System for a system actor", async () => {
    stubApi({
      "GET /api/v1/audit-logs": page([
        log("a1"),
        log("a2", {
          actor_id: null,
          actor_name: null,
          actor_type: "system",
          action: "deployment.expired",
        }),
      ]),
    });
    renderWithClient(<AuditLogTable />);
    expect(await screen.findByText("Dana Developer")).toBeTruthy();
    expect(screen.getByText("System")).toBeTruthy();
    expect(screen.getByText("deployment.expired")).toBeTruthy();
  });

  it("sends the search params as filters", async () => {
    search = `target_type=deployment&target_id=${DID}&actor=${UID}`;
    const fetchMock = stubApi({ "GET /api/v1/audit-logs": page([log("a1")]) });
    renderWithClient(<AuditLogTable />);
    await screen.findByText("Dana Developer");
    const url = new URL(requestsTo(fetchMock, "GET /api/v1/audit-logs")[0].url);
    expect(url.searchParams.get("target_type")).toBe("deployment");
    expect(url.searchParams.get("target_id")).toBe(DID);
    expect(url.searchParams.get("actor")).toBe(UID);
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeTruthy();
  });

  it("shows an empty state", async () => {
    stubApi({ "GET /api/v1/audit-logs": page([]) });
    renderWithClient(<AuditLogTable />);
    expect(await screen.findByText("No audit entries")).toBeTruthy();
  });

  it("says a page past the last entry is past the end, not empty", async () => {
    search = "page=9";
    stubApi({
      "GET /api/v1/audit-logs": {
        status: 200,
        body: { items: [], total: 3, page: 9, page_size: 20 },
      },
    });
    renderWithClient(<AuditLogTable />);
    expect(await screen.findByText("This page is past the last entry.")).toBeTruthy();
    expect(screen.queryByText("Nothing has been recorded yet.")).toBeNull();
  });

  it("shows an error with a retry", async () => {
    stubApi({ "GET /api/v1/audit-logs": errorReply(500, "internal_error") });
    renderWithClient(<AuditLogTable />);
    expect(await screen.findByRole("alert", {}, { timeout: 8000 })).toBeTruthy();
  }, 10000);
});

describe("DeploymentApprovals", () => {
  it("shows the reviewer and the decision", async () => {
    stubApi({
      "GET /api/v1/audit-logs": page([
        log("a1", {
          action: "deployment.approval_decided",
          actor_name: "Rita Reviewer",
          details: { decision: "approve" },
        }),
        log("a2"),
      ]),
    });
    renderWithClient(<DeploymentApprovals deploymentId={DID} gated status="awaiting_approval" />);
    expect(await screen.findByText("Rita Reviewer")).toBeTruthy();
    expect(screen.getByText(/Approved/)).toBeTruthy();
  });

  it("refetches the decisions when the deployment's status changes", async () => {
    const fetchMock = stubApi({ "GET /api/v1/audit-logs": page([log("a2")]) });
    const client = makeQueryClient();
    const card = (status: "awaiting_approval" | "rejected") => (
      <QueryClientProvider client={client}>
        <DeploymentApprovals deploymentId={DID} gated status={status} />
      </QueryClientProvider>
    );
    const view = render(card("awaiting_approval"));
    await screen.findByText("No decisions yet");
    view.rerender(card("rejected"));
    await waitFor(() => expect(requestsTo(fetchMock, "GET /api/v1/audit-logs").length).toBe(2));
  });

  it("says no decisions yet, or no approval needed", async () => {
    stubApi({ "GET /api/v1/audit-logs": page([log("a2")]) });
    renderWithClient(<DeploymentApprovals deploymentId={DID} gated status="awaiting_approval" />);
    expect(await screen.findByText("No decisions yet")).toBeTruthy();
    cleanup();
    renderWithClient(<DeploymentApprovals deploymentId={DID} gated={false} status="queued" />);
    expect(await screen.findByText("No approval needed")).toBeTruthy();
  });
});
