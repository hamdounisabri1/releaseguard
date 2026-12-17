// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ReleaseNotesPanel } from "@/components/releases/release-notes-panel";
import type { AIReleaseNotes, ReleaseNotesView } from "@/services/ai";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(cleanup);

const RID = "11111111-1111-4111-8111-111111111111";
const ROUTE = `GET /api/v1/releases/${RID}/release-notes`;
const POST = `POST /api/v1/releases/${RID}/release-notes`;
const ME = "GET /api/v1/auth/me";

const OK_NOTES: AIReleaseNotes = {
  id: "n1",
  release_id: RID,
  analysis_version: 1,
  status: "ok",
  error_code: null,
  title: "Faster checkout",
  summary: "This release speeds up the checkout page.",
  highlights: ["Cached cart totals", "Fixed a retry bug"],
  model_provider: "anthropic",
  model_id: "test-model",
  created_at: "2026-12-01T09:00:00Z",
};
const UNAVAILABLE: AIReleaseNotes = {
  ...OK_NOTES,
  status: "unavailable",
  error_code: "timeout",
  title: null,
  summary: null,
  highlights: null,
};

function reply(body: Partial<ReleaseNotesView>) {
  return { status: 200, body: { enabled: true, in_progress: false, notes: null, ...body } };
}

type Role = "developer" | "viewer" | "reviewer";
function stub(routes: Parameters<typeof stubApi>[0], role: Role = "developer") {
  return stubApi({ [ME]: meReply(role), ...routes });
}

describe("ReleaseNotesPanel", () => {
  it("shows the notes once the job has finished, labelled AI-generated", async () => {
    stub({ [ROUTE]: reply({ notes: OK_NOTES }) });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);

    expect(await screen.findByText("Faster checkout")).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("speeds up the checkout page");
    expect(text).toContain("Cached cart totals");
    expect(text).toContain("AI-generated");
    expect(text).toContain("anthropic · test-model");
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeTruthy();
  });

  it("shows the status and no button while in progress", async () => {
    stub({ [ROUTE]: reply({ in_progress: true }) });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    expect(await screen.findByText("Generating…")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("explains that AI is off and offers no button", async () => {
    stub({ [ROUTE]: reply({ enabled: false }) });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    expect(await screen.findByText(/AI assistant isn't configured/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it.each(["viewer", "reviewer"] as const)("gives a %s no button", async (role) => {
    stub({ [ROUTE]: reply({}) }, role);
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    expect(await screen.findByText(/Only Admins and Developers/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows neither the button nor the permission note while the role is unknown", async () => {
    stubApi({ [ME]: errorReply(400, "bad_request"), [ROUTE]: reply({}) });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    expect(await screen.findByText("No AI release notes yet")).toBeTruthy();
    expect(screen.queryByText(/Only Admins and Developers/)).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("lets a Developer generate, then shows in progress", async () => {
    const fetchMock = stub({
      [ROUTE]: reply({}),
      [POST]: { status: 202, body: { enabled: true, in_progress: true, notes: null } },
    });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Generate release notes" }));

    expect(await screen.findByText("Generating…")).toBeTruthy();
    expect(requestsTo(fetchMock, POST)).toHaveLength(1);
  });

  it("polls while in progress until the notes arrive", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      stub({
        [ROUTE]: () => (calls++ === 0 ? reply({ in_progress: true }) : reply({ notes: OK_NOTES })),
      });
      renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
      await screen.findByText("Generating…");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(await screen.findByText("Faster checkout")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows an unavailable draft as a status with its reason", async () => {
    stub({ [ROUTE]: reply({ notes: UNAVAILABLE }) });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    const title = await screen.findByText("Release notes unavailable");
    expect(title.closest("[role=status]")?.textContent).toContain("took too long");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Generate release notes" })).toBeTruthy();
  });

  it("shows a failed request as an alert", async () => {
    stub({
      [ROUTE]: reply({}),
      [POST]: errorReply(409, "ai_disabled", "AI is off."),
    });
    renderWithClient(<ReleaseNotesPanel releaseId={RID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Generate release notes" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("isn't configured");
  });
});
