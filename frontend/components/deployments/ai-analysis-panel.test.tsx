// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AIAnalysisPanel } from "@/components/deployments/ai-analysis-panel";
import type { AIAnalysis, AIReport } from "@/services/ai";
import { errorReply, renderWithClient, stubApi } from "@/test-utils/api-stub";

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

describe("AIAnalysisPanel", () => {
  it("shows an ok report, labelled AI-generated and read-only, with no controls", async () => {
    stubApi({ [ROUTE]: reply({ report: OK_REPORT }) });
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
    stubApi({ [ROUTE]: reply({ report: { ...OK_REPORT, evidence: [] } }) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("No excerpts")).toBeTruthy();
  });

  it("shows an unavailable analysis as a status, never an error", async () => {
    stubApi({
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
    stubApi({ [ROUTE]: reply({ enabled: false }) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("AI assistant isn't configured")).toBeTruthy();
  });

  it("shows an empty state when there is no report yet", async () => {
    stubApi({ [ROUTE]: reply({}) });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("No analysis yet")).toBeTruthy();
  });

  it("keeps a failed load inside the card, with a retry", async () => {
    stubApi({ [ROUTE]: errorReply(500, "internal_error", "Boom.") });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(
      await screen.findByRole("button", { name: "Try again" }, { timeout: 8000 }),
    ).toBeTruthy();
    expect(screen.getByText("AI analysis")).toBeTruthy();
  }, 15000);

  it("shows not found for a 404", async () => {
    stubApi({ [ROUTE]: errorReply(404, "not_found", "No such deployment.") });
    renderWithClient(<AIAnalysisPanel deploymentId={DID} />);
    expect(await screen.findByText("Not found")).toBeTruthy();
  });
});
