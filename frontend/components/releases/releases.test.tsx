// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ReleaseDetails } from "@/components/releases/release-details";
import { ReleasesTab } from "@/components/releases/releases-tab";
import type { Release } from "@/services/releases";
import { errorReply, renderWithClient, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => params,
}));

afterEach(() => {
  cleanup();
  params = {};
});

const DIGEST = `sha256:${"ab".repeat(32)}`;

const RELEASE: Release = {
  id: "r1",
  application_id: "a1",
  version: "1.4.0",
  commit_sha: "0123456789abcdef0123456789abcdef01234567",
  branch: "main",
  image_repository: "ghcr.io/acme/taskflow",
  image_tag: "1.4.0",
  image_digest: DIGEST,
  source: "ci",
  workflow_run_id: 987,
  workflow_url: "https://github.com/acme/taskflow/actions/runs/987",
  created_by: null,
  release_notes: null,
  created_at: "2026-12-01T09:00:00Z",
};

const page = (items: Release[]) => ({
  status: 200,
  body: { items, total: items.length, page: 1, page_size: 50 },
});

describe("ReleasesTab", () => {
  it("lists releases linking to their details", async () => {
    stubApi({ "GET /api/v1/applications/a1/releases": page([RELEASE]) });
    renderWithClient(<ReleasesTab applicationId="a1" />);

    const link = await screen.findByRole("link", { name: "1.4.0" });
    expect(link.getAttribute("href")).toBe("/releases/r1");
    expect(screen.getByText("0123456789ab")).toBeTruthy();
    expect(screen.getByText("CI")).toBeTruthy();
  });

  it("shows the loading state, then the empty state", async () => {
    stubApi({ "GET /api/v1/applications/a1/releases": page([]) });
    renderWithClient(<ReleasesTab applicationId="a1" />);

    expect(screen.getByText("Loading releases…")).toBeTruthy();
    expect(await screen.findByText("No releases yet")).toBeTruthy();
  });

  it("shows an error with a retry on a 5xx", async () => {
    stubApi({
      "GET /api/v1/applications/a1/releases": errorReply(503, "unavailable", "Try later."),
    });
    renderWithClient(<ReleasesTab applicationId="a1" />);

    expect((await screen.findByRole("alert", {}, { timeout: 5000 })).textContent).toContain(
      "Try later.",
    );
    expect(screen.getByRole("button", { name: /try again/i })).toBeTruthy();
  });
});

describe("ReleaseDetails", () => {
  it("shows version, commit, digest, source and the workflow run", async () => {
    params = { releaseId: "r1" };
    stubApi({ "GET /api/v1/releases/r1": { status: 200, body: RELEASE } });
    renderWithClient(<ReleaseDetails />);

    expect((await screen.findByRole("heading", { level: 1 })).textContent).toContain(
      "Release 1.4.0",
    );
    expect(screen.getByText(DIGEST)).toBeTruthy();
    expect(screen.getByText(RELEASE.commit_sha)).toBeTruthy();
    const run = screen.getByRole("link", { name: /run 987/i });
    expect(run.getAttribute("href")).toBe(RELEASE.workflow_url);
  });

  it("has no workflow link for a manual release", async () => {
    params = { releaseId: "r1" };
    stubApi({
      "GET /api/v1/releases/r1": {
        status: 200,
        body: { ...RELEASE, source: "manual", workflow_run_id: null, workflow_url: null },
      },
    });
    renderWithClient(<ReleaseDetails />);

    expect(await screen.findByText("Registered by hand")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /run/i })).toBeNull();
  });

  it("shows not-found for a release of another workspace (the API's 404)", async () => {
    params = { releaseId: "foreign" };
    stubApi({ "GET /api/v1/releases/foreign": errorReply(404, "not_found", "Not found.") });
    renderWithClient(<ReleaseDetails />);

    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(screen.queryByText(/Release /)).toBeNull();
  });
});
