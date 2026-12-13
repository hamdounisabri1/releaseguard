// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConnectionChecklist } from "@/components/applications/connection-checklist";
import type { Connection, ConnectionItem } from "@/services/connection";
import { errorReply, meReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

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
const ME = "GET /api/v1/auth/me";
const ENVS = "GET /api/v1/applications/a1/environments";
const rows = (container: HTMLElement) =>
  Array.from(container.querySelectorAll("[data-item]")).map((el) => el.textContent ?? "");
const WIZARD = "/applications/a1/connect?step=";

describe("ConnectionChecklist", () => {
  it("opens the to-do items in order, folds the done ones, and never spins", async () => {
    stubApi({
      [ME]: meReply("admin"),
      [KEY]: {
        status: 200,
        body: connection(["done", "done", "pending", "pending", "pending", "pending"]),
      },
    });
    const { container } = renderWithClient(<ConnectionChecklist applicationId="a1" />);
    await screen.findByText("2 of 6 done");
    expect(container.querySelector(".animate-spin")).toBeNull();
    const open = rows(container);
    expect(open).toHaveLength(4);
    expect(open[0]).toContain("Repository linked");
    expect(open[0]).toContain("To do");
    expect(open[3]).toContain("First deployment");
    const bar = screen.getByRole("progressbar", { name: "Connection progress" });
    expect(bar.getAttribute("aria-valuenow")).toBe("2");
    expect(bar.getAttribute("aria-valuemax")).toBe("6");
    // The two done items are hidden until Show.
    expect(screen.queryByText(/GitHub App connected/)).toBeNull();
    const toggle = screen.getByRole("button", { name: "Show" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByText(/GitHub App connected/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Hide" }).getAttribute("aria-expanded")).toBe("true");
  });

  it("puts a failed item first, keeping its alert, and names the environment", async () => {
    const base = connection(["done", "done", "done", "pending", "done", "done"]);
    stubApi({
      [ME]: meReply("viewer"),
      [KEY]: {
        status: 200,
        body: {
          ...base,
          complete: false,
          items: [
            ...base.items,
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
    const { container } = renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("then Test again.");
    const open = rows(container);
    expect(open[0]).toContain("Health URL tested · Production");
    expect(open[0]).toContain("Failed");
    expect(open[1]).toContain("Setup pull request merged");
  });

  it("shows the Guide link to GitHub on an item", async () => {
    stubApi({
      [ME]: meReply("viewer"),
      [KEY]: { status: 200, body: connection(["done", "failed"]) },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const link = (await screen.findByRole("link", { name: /Guide/ })) as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(
      "https://github.com/hamdounisabri1/releaseguard/blob/main/docs/CONNECT_YOUR_REPOSITORY.md#repository_listed",
    );
    expect(link.getAttribute("target")).toBe("_blank");
  });

  it("gives an Admin the Connect GitHub and Pick repository actions", async () => {
    stubApi({
      [ME]: meReply("admin"),
      [KEY]: { status: 200, body: connection(["pending", "pending", "done"]) },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const github = await screen.findByRole("link", { name: "Connect GitHub" });
    expect(github.getAttribute("href")).toBe("/settings/github");
    const pick = await screen.findByRole("link", { name: "Pick repository" });
    expect(pick.getAttribute("href")).toBe(`${WIZARD}repository`);
  });

  it("tells a Viewer to ask an Admin and shows no action", async () => {
    stubApi({
      [ME]: meReply("viewer"),
      [KEY]: { status: 200, body: connection(["pending", "done", "done", "pending"]) },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText(/Ask an Admin to connect GitHub/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Connect GitHub" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Request setup PR" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Open Releases" })).toBeNull();
  });

  it("gives a Developer the wizard links but no health URL button", async () => {
    const base = connection(["done", "done", "done", "pending", "done", "done"]);
    stubApi({
      [ME]: meReply("developer"),
      [KEY]: {
        status: 200,
        body: {
          ...base,
          complete: false,
          items: [
            ...base.items,
            {
              key: "health_url",
              status: "pending",
              detail: "No health URL.",
              fix_hint: null,
              guide_url: null,
              environment_id: "e1",
              environment_type: "development",
            },
          ],
        },
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const pr = await screen.findByRole("link", { name: "Request setup PR" });
    expect(pr.getAttribute("href")).toBe(`${WIZARD}setup-pr`);
    expect(screen.getByText(/Ask an Admin to set the health URL/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Set health URL" })).toBeNull();
  });

  it("offers an Admin Set health URL when the environment has none", async () => {
    const base = connection(["done", "done", "done", "done", "done", "done"]);
    stubApi({
      [ME]: meReply("admin"),
      [ENVS]: {
        status: 200,
        body: [{ id: "e1", environment_type: "development", health_url: null }],
      },
      [KEY]: {
        status: 200,
        body: {
          ...base,
          complete: false,
          items: [
            ...base.items,
            {
              key: "health_url",
              status: "pending",
              detail: "No health URL.",
              fix_hint: null,
              guide_url: null,
              environment_id: "e1",
              environment_type: "development",
            },
          ],
        },
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const link = await screen.findByRole("link", { name: "Set health URL" });
    expect(link.getAttribute("href")).toBe("/applications/a1/environments/e1");
  });

  it("Check refetches and says Still to do, then Done when the reply changed", async () => {
    let calls = 0;
    const mock = stubApi({
      [ME]: meReply("admin"),
      [KEY]: () => {
        calls += 1;
        return { status: 200, body: connection(calls < 3 ? ["pending"] : ["done"]) };
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const check = await screen.findByRole("button", { name: /^Check GitHub App connected/ });
    fireEvent.click(check);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Still to do"));
    expect(requestsTo(mock, KEY)).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: /^Check GitHub App connected/ }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Done ✓"));
  });

  it("Check says it couldn't check when the refetch fails, never Still to do", async () => {
    let calls = 0;
    stubApi({
      [ME]: meReply("admin"),
      [KEY]: () => {
        calls += 1;
        return calls === 1
          ? { status: 200, body: connection(["pending"]) }
          : errorReply(400, "bad_request");
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    fireEvent.click(await screen.findByRole("button", { name: /^Check GitHub App connected/ }));
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toBe("Couldn't check right now. Try again."),
    );
  });

  it("falls back to the environment settings link when the environments fail to load", async () => {
    const base = connection(["done", "done", "done", "done", "done", "done"]);
    stubApi({
      [ME]: meReply("admin"),
      [ENVS]: errorReply(403, "forbidden"),
      [KEY]: {
        status: 200,
        body: {
          ...base,
          complete: false,
          items: [
            ...base.items,
            {
              key: "health_url",
              status: "pending",
              detail: "No health URL.",
              fix_hint: null,
              guide_url: null,
              environment_id: "e1",
              environment_type: "development",
            },
          ],
        },
      },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    const link = await screen.findByRole("link", { name: "Open environment settings" });
    expect(link.getAttribute("href")).toBe("/applications/a1/environments/e1");
  });

  it("Open Releases switches the tab", async () => {
    stubApi({
      [ME]: meReply("developer"),
      [KEY]: {
        status: 200,
        body: connection(["done", "done", "done", "done", "done", "pending"]),
      },
    });
    const onShowTab = vi.fn();
    renderWithClient(<ConnectionChecklist applicationId="a1" onShowTab={onShowTab} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Releases" }));
    expect(onShowTab).toHaveBeenCalledWith("releases");
  });

  it("polls while pending and stops once everything is done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    const mock = stubApi({
      [ME]: meReply("admin"),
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
    stubApi({ [ME]: meReply("admin"), [KEY]: { status: 200, body: connection(["done"]) } });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText(/Connected: every step is done/)).toBeTruthy();
    expect(screen.getByText("6 done")).toBeTruthy();
  });

  it("shows permission denied on 403", async () => {
    stubApi({ [ME]: meReply("admin"), [KEY]: errorReply(403, "forbidden") });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText(/doesn't allow you to view this page/)).toBeTruthy();
  });

  it("shows an error with Try again on 500", async () => {
    stubApi({ [ME]: meReply("admin"), [KEY]: errorReply(500, "internal_error") });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(
      await screen.findByRole("button", { name: /try again/i }, { timeout: 8000 }),
    ).toBeTruthy();
  }, 10000);

  it("shows an empty state when there are no items", async () => {
    stubApi({
      [ME]: meReply("admin"),
      [KEY]: { status: 200, body: { application_id: "a1", complete: false, items: [] } },
    });
    renderWithClient(<ConnectionChecklist applicationId="a1" />);
    expect(await screen.findByText("No checklist yet")).toBeTruthy();
  });

  it("keeps the list when a background refetch fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    stubApi({
      [ME]: meReply("admin"),
      [KEY]: () => {
        calls += 1;
        return calls === 1
          ? { status: 200, body: connection(["pending"]) }
          : errorReply(400, "bad_request");
      },
    });
    const { container } = renderWithClient(<ConnectionChecklist applicationId="a1" />);
    await screen.findByText(/Connection checklist/);
    await act(() => vi.advanceTimersByTimeAsync(5100));
    expect(calls).toBeGreaterThan(1);
    expect(rows(container)).toHaveLength(1);
  });
});
