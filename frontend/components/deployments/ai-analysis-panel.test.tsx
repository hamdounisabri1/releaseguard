// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AIAnalysisPanel } from "@/components/deployments/ai-analysis-panel";
import type { AIAnalysis, AIReport } from "@/services/ai";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(cleanup);

const DID = "11111111-1111-4111-8111-111111111111";
const ROUTE = `GET /api/v1/deployments/${DID}/ai-analysis`;

const OK_REPORT: AIReport = {
  id: "r1",
  deployment_id: DID,
  analysis_version: 1,
  status: "ok",
  error_code: null,
  summary: "The deploy script could not log in to the registry.",
  category: "permissions",
  severity: "high",
  probable_cause: "The registry token expired.",
  evidence: ["Error: unauthorized: authentication required"],
  recommendations: ["Rotate the registry token."],
  model_provider: "anthropic",
  model_id: "test-model",
  created_at: "2026-12-01T09:00:00Z",
};

function reply(body: Partial<AIAnalysis>) {
  return { status: 200, body: { enabled: true, in_progress: false, report: null, ...body } };
}

const POST = `POST /api/v1/deployments/${DID}/ai-analysis`;
const ME = "GET /api/v1/auth/me";
const UNAVAILABLE: AIReport = {
  ...OK_REPORT,
  status: "unavailable",
  error_code: "timeout",
  summary: null,
  category: null,
  severity: null,
  probable_cause: null,
  evidence: null,
  recommendations: null,
};

function stub(routes: Parameters<typeof stubApi>[0], role: "developer" | "viewer" = "developer") {
  return stubApi({ [ME]: meReply(role), ...routes });
}

describe("AIAnalysisPanel", () => {
  it("shows an ok report, labelled AI-generated and read-only, with no edit controls", async () => {
    stub({ [ROUTE]: reply({ report: OK_REPORT }) }, "viewer");
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);

    expect(await screen.findByText(/unauthorized: authentication required/)).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("could not log in to the registry");
    expect(text).toContain("Permissions");
    expect(text).toContain("High");
    expect(text).toContain("AI-generated hypothesis");
    expect(text).toContain("The registry token expired.");
    expect(text).toContain("Rotate the registry token.");
    expect(text).toContain("read-only");
    expect(text).toContain("anthropic · test-model");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("shows No excerpts when the report has no evidence", async () => {
    stub({ [ROUTE]: reply({ report: { ...OK_REPORT, evidence: [] } }) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("No excerpts")).toBeTruthy();
  });

  it("shows an unavailable analysis as a status, never an error", async () => {
    stub({
      [ROUTE]: reply({
        report: {
          ...OK_REPORT,
          status: "unavailable",
          error_code: "invalid_output",
          summary: null,
          category: null,
          severity: null,
          probable_cause: null,
          evidence: null,
          recommendations: null,
        },
      }),
    });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);

    const title = await screen.findByText("Analysis unavailable");
    const status = title.closest("[role=status]");
    expect(status).not.toBeNull();
    expect(status?.textContent).toContain("Analysis unavailable");
    expect(status?.textContent).toContain("didn't have the expected shape");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says the assistant isn't configured when AI is disabled", async () => {
    stub({ [ROUTE]: reply({ enabled: false }) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("AI assistant isn't configured")).toBeTruthy();
  });

  it("shows an empty state when there is no report yet", async () => {
    stub({ [ROUTE]: reply({}) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("No analysis yet")).toBeTruthy();
  });

  it("keeps a failed load inside the card, with a retry", async () => {
    stub({ [ROUTE]: errorReply(500, "internal_error", "Boom.") });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(
      await screen.findByRole("button", { name: "Try again" }, { timeout: 8000 }),
    ).toBeTruthy();
    expect(screen.getByText("AI analysis")).toBeTruthy();
  }, 15000);

  it("polls while in progress until the report arrives, then stops", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      const fetchMock = stub({
        [ROUTE]: () =>
          calls++ === 0 ? reply({ in_progress: true }) : reply({ report: OK_REPORT }),
      });
      renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
      const status = await screen.findByText("Analyzing the failure…");
      expect(status.closest("[role=status]")?.getAttribute("aria-live")).toBe("polite");
      expect(screen.queryByRole("button", { name: /retry|analyze again/i })).toBeNull();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(await screen.findByText(/unauthorized: authentication required/)).toBeTruthy();
      expect(screen.queryByText("Analyzing the failure…")).toBeNull();

      const count = requestsTo(fetchMock, ROUTE).length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9000);
      });
      expect(requestsTo(fetchMock, ROUTE)).toHaveLength(count);
    } finally {
      vi.useRealTimers();
    }
  });

  it("lets a Developer retry an unavailable analysis", async () => {
    let posted = false;
    const fetchMock = stub({
      [ROUTE]: () => reply(posted ? { report: OK_REPORT } : { report: UNAVAILABLE }),
      [POST]: () => {
        posted = true;
        return { status: 202, body: { enabled: true, in_progress: true, report: UNAVAILABLE } };
      },
    });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry analysis" }));

    expect(await screen.findByText("Analyzing the failure…")).toBeTruthy();
    expect(requestsTo(fetchMock, POST)).toHaveLength(1);
    expect(screen.getByText("Previous analysis")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /retry|analyze again/i })).toBeNull();
  });

  it("offers Analyze again on an ok report", async () => {
    stub({ [ROUTE]: reply({ report: OK_REPORT }) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByRole("button", { name: "Analyze again" })).toBeTruthy();
  });

  it("gives a Viewer no retry button", async () => {
    stub({ [ROUTE]: reply({ report: UNAVAILABLE }) }, "viewer");
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText(/Ask an Admin, Developer or Reviewer to retry/)).toBeTruthy();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("shows a 403 on retry as an alert", async () => {
    stub({
      [ROUTE]: reply({ report: UNAVAILABLE }),
      [POST]: errorReply(403, "forbidden", "No."),
    });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry analysis" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Viewers can't request an analysis.");
  });

  it("shows a 409 ai_disabled on retry as an alert", async () => {
    stub({
      [ROUTE]: reply({ report: UNAVAILABLE }),
      [POST]: errorReply(409, "ai_disabled", "AI is off."),
    });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry analysis" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("isn't configured");
  });

  it("shows not found for a 404", async () => {
    stub({ [ROUTE]: errorReply(404, "not_found", "No such deployment.") });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("Not found")).toBeTruthy();
  });
});
