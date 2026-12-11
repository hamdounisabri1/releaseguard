// @vitest-environment jsdom
import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConnectionChecklist } from "@/components/applications/connection-checklist";
import type { Connection, ConnectionItem } from "@/services/connection";
import { errorReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const KEYS = [
  "github_app",
  "repository_listed",
  "repository_id",
  "setup_pull_request",
  "first_release",
  "first_deployment",
] as const;

function connection(statuses: Array<ConnectionItem["status"]>): Connection {
  const items = KEYS.map((key, i) => ({
    key,
    status: statuses[i] ?? "done",
    detail: `Detail of ${key}.`,
    fix_hint: statuses[i] === "done" ? null : `Fix ${key}.`,
    guide_url: `docs/CONNECT_YOUR_REPOSITORY.md#${key}`,
  }));
  return {
    application_id: "a1",
    complete: items.every((item) => item.status === "done"),
    items,
  };
}

const KEY = "GET /api/v1/applications/a1/connection";

describe("ConnectionChecklist", () => {
  it("lists the six items in order with a text status", async () => {
    stubApi({
      [KEY]: {
        status: 200,
        body: connection(["done", "done", "pending", "pending", "pending", "pending"]),
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const items = await screen.findAllByRole("listitem");
    expect(items).toHaveLength(6);
    expect(items[0]?.textContent).toContain("GitHub App connected (Done)");
    expect(items[2]?.textContent).toContain("Repository linked (Pending)");
    expect(items[5]?.textContent).toContain("First deployment (Pending)");
  });

  it("shows one health URL item per environment, naming it, with the failed test's hint", async () => {
    const base = connection(["done", "done", "done", "done", "done", "done"]);
    stubApi({
      [KEY]: {
        status: 200,
        body: {
          ...base,
          complete: false,
          items: [
            ...base.items,
            {
              key: "health_url",
              status: "done",
              detail: "ok",
              fix_hint: null,
              guide_url: null,
              environment_id: "e1",
              environment_type: "development",
            },
            {
              key: "health_url",
              status: "failed",
              detail: "The last test failed (blocked: address_not_allowed).",
              fix_hint: "Fix the URL in the environment settings, then Test again.",
              guide_url: null,
              environment_id: "e2",
              environment_type: "production",
            },
          ],
        },
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("then Test again.");
    const items = await screen.findAllByRole("listitem");
    expect(items).toHaveLength(8);
    expect(items[6]?.textContent).toContain("Health URL tested (Development) (Done)");
    expect(items[7]?.textContent).toContain("Health URL tested (Production) (Failed)");
  });

  it("shows the fix and a GitHub guide link on a failed item", async () => {
    stubApi({
      [KEY]: {
        status: 200,
        body: connection(["done", "failed", "pending", "pending", "pending", "pending"]),
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Fix repository_listed.");
    const link = alert.querySelector("a");
    expect(link?.getAttribute("href")).toBe(
      "https://github.com/hamdounisabri1/releaseguard/blob/main/docs/CONNECT_YOUR_REPOSITORY.md#repository_listed",
    );
    expect(link?.textContent).toContain("Read the guide step");
  });

  it("polls while pending and stops once everything is done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    const mock = stubApi({
      [KEY]: () => {
        calls += 1;
        return {
          status: 200,
          body: connection(calls === 1 ? ["pending"] : ["done"]),
        };
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    await screen.findByText(/Connection checklist/);
    expect(requestsTo(mock, KEY)).toHaveLength(1);
    await act(() => vi.advanceTimersByTimeAsync(5100));
    expect(requestsTo(mock, KEY)).toHaveLength(2);
    expect(screen.getByText(/Connected: every step is done/)).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(15000));
    expect(requestsTo(mock, KEY)).toHaveLength(2);
  });

  it("shows a one-line summary when complete", async () => {
    stubApi({ [KEY]: { status: 200, body: connection(["done"]) } });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText(/Connected: every step is done/)).toBeTruthy();
  });

  it("shows permission denied on 403", async () => {
    stubApi({ [KEY]: errorReply(403, "forbidden") });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText(/doesn't allow you to view this page/)).toBeTruthy();
  });

  it("shows an error with Try again on 500", async () => {
    stubApi({ [KEY]: errorReply(500, "internal_error") });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(
      await screen.findByRole("button", { name: /try again/i }, { timeout: 8000 }),
    ).toBeTruthy();
  }, 10000);

  it("shows an empty state when there are no items", async () => {
    stubApi({
      [KEY]: { status: 200, body: { application_id: "a1", complete: false, items: [] } },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText("No checklist yet")).toBeTruthy();
  });

  it("keeps the list when a background refetch fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    stubApi({
      [KEY]: () => {
        calls += 1;
        return calls === 1
          ? { status: 200, body: connection(["pending"]) }
          : errorReply(400, "bad_request");
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    await screen.findByText(/Connection checklist/);
    await act(() => vi.advanceTimersByTimeAsync(5100));
    expect(calls).toBeGreaterThan(1);
    expect(screen.getAllByRole("listitem")).toHaveLength(6);
  });
});
