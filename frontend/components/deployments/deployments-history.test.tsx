// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DeploymentsHistory,
  localDayEnd,
  localDayStart,
  toDateInput,
} from "@/components/deployments/deployments-history";
import type { Deployment } from "@/services/deployments";
import { errorReply, renderWithClient, requestsTo, stubApi } from "@/test-utils/api-stub";

vi.mock("@/lib/env", () => ({ apiBaseUrl: "http://api.test/api/v1" }));

let search = "";
const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  usePathname: () => "/deployments",
  useSearchParams: () => new URLSearchParams(search),
}));

afterEach(() => {
  cleanup();
  push.mockReset();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  search = "";
});

const LIST = "GET /api/v1/deployments";
const ROW: Deployment = {
  id: "d1",
  release_id: "r1",
  environment_id: "e1",
  operation_type: "deploy",
  rollback_of_deployment_id: null,
  status: "succeeded",
  requested_by: "u1",
  requested_by_name: "Dana Developer",
  reason: null,
  workflow_run_id: null,
  workflow_url: null,
  error_code: null,
  error_summary: null,
  created_at: "2026-12-01T09:00:00Z",
  dispatched_at: null,
  finished_at: null,
  application_id: "a1",
  application_name: "TaskFlow",
  environment_type: "staging",
  release_version: "1.4.0",
};

function page(items: Deployment[], total = items.length, number = 1) {
  return { status: 200, body: { items, total, page: number, page_size: 20 } };
}

function setup(list: Parameters<typeof stubApi>[0][string] = page([ROW])) {
  const api = stubApi({
    [LIST]: list,
    "GET /api/v1/applications": {
      status: 200,
      body: { items: [{ id: "a1", name: "TaskFlow" }], total: 1, page: 1, page_size: 100 },
    },
  });
  renderWithClient(<DeploymentsHistory />);
  return api;
}

const sent = (api: ReturnType<typeof stubApi>) =>
  new URL(requestsTo(api, LIST)[0].url).searchParams;

const pushed = () => new URL(push.mock.calls.at(-1)?.[0] as string, "http://web.test").searchParams;

const input = (label: string) => screen.getByLabelText(label) as HTMLInputElement;

const row = () => screen.findByRole("link", { name: "TaskFlow 1.4.0 to Staging" });

describe("DeploymentsHistory", () => {
  it("sends the URL's filters to the API and shows them in the controls", async () => {
    const from = localDayStart("2026-12-01");
    const to = localDayEnd("2026-12-03");
    search = `application_id=a1&environment_type=staging&status=succeeded&actor=u1&from=${from}&to=${to}&page=2`;
    const api = setup(page([ROW], 21, 2));
    await row();

    expect(Object.fromEntries(sent(api))).toEqual({
      application_id: "a1",
      environment_type: "staging",
      status: "succeeded",
      actor: "u1",
      from,
      to,
      page: "2",
      page_size: "20",
    });
    expect(input("Status").value).toBe("succeeded");
    expect(input("Environment").value).toBe("staging");
    expect(input("From").value).toBe("2026-12-01");
    expect(input("To").value).toBe("2026-12-03");
    expect(screen.getByText(/Requested by Dana Developer/)).toBeTruthy();
    expect(screen.queryByText(/Showing the newest/)).toBeNull();
  });

  it("pushes a changed filter to the URL and starts from the first page", async () => {
    search = "environment_type=staging&page=2";
    setup(page([ROW], 21, 2));
    await row();

    fireEvent.change(input("Status"), { target: { value: "failed" } });
    expect(Object.fromEntries(pushed())).toEqual({
      environment_type: "staging",
      status: "failed",
    });
    fireEvent.change(input("To"), { target: { value: "2026-12-03" } });
    fireEvent.blur(input("To"));
    expect(pushed().get("to")).toBe(localDayEnd("2026-12-03"));
    expect(pushed().has("page")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(push).toHaveBeenLastCalledWith("/deployments");
  });

  it("does not push a year that is still being typed", async () => {
    setup();
    await row();

    fireEvent.change(input("From"), { target: { value: "0002-03-01" } });
    fireEvent.keyDown(input("From"), { key: "Enter" });
    expect(push).not.toHaveBeenCalled();
    expect(input("From").value).toBe("0002-03-01");
  });

  it("keeps both of two filters changed before the first navigation lands", async () => {
    setup();
    await row();

    // `search`, and so `useSearchParams()`, still holds the old URL for the second change.
    fireEvent.change(input("Status"), { target: { value: "failed" } });
    fireEvent.change(input("Environment"), { target: { value: "production" } });
    expect(Object.fromEntries(pushed())).toEqual({
      status: "failed",
      environment_type: "production",
    });
  });

  it("applies a typed date once, after the typing pauses", async () => {
    search = `from=${localDayStart("2026-12-05")}`;
    setup();
    await row();
    vi.useFakeTimers();

    fireEvent.change(input("From"), { target: { value: "2026-12-01" } });
    act(() => void vi.advanceTimersByTime(300));
    fireEvent.change(input("From"), { target: { value: "2026-12-15" } });
    act(() => void vi.advanceTimersByTime(300));
    expect(push).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(300));
    expect(push).toHaveBeenCalledTimes(1);
    expect(pushed().get("from")).toBe(localDayStart("2026-12-15"));
    fireEvent.blur(input("From"));
    expect(push).toHaveBeenCalledTimes(1);
  });

  it("narrows the list to a clicked requester", async () => {
    setup();
    await row();

    fireEvent.click(screen.getByRole("button", { name: "Dana Developer" }));
    expect(pushed().get("actor")).toBe("u1");
  });

  it("names an automatic deployment's requester Policy", async () => {
    setup(page([{ ...ROW, requested_by: null, requested_by_name: null }]));
    await row();

    expect(screen.getByText("Policy")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Policy" })).toBeNull();
  });

  it.each([
    ["status", "bogus"],
    ["page", "abc"],
    ["from", "garbage"],
    ["to", "garbage"],
  ])("shows the API's 422 for %s=%s with the filters still usable", async (key, value) => {
    search = `${key}=${value}`;
    const api = setup(errorReply(422, "validation_error", "Request validation failed."));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Request validation failed.");
    expect(sent(api).get(key)).toBe(value);
    expect(input("Status")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(push).toHaveBeenLastCalledWith("/deployments");
  });

  it("says when nothing has been deployed", async () => {
    setup(page([]));

    expect(await screen.findByText("Nothing has been deployed yet.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("says when the page is past the last one and leads back", async () => {
    search = "page=9";
    setup(page([], 25, 9));

    expect(await screen.findByText("This page is past the last deployment.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(pushed().get("page")).toBe("2");
  });
});

describe("date bounds", () => {
  it.each(["2026-03-29", "2026-10-25"])("are local midnights around %s", (date) => {
    // Both days change the clock in Europe.
    vi.stubEnv("TZ", "Europe/Paris");
    const start = new Date(localDayStart(date));
    const end = new Date(localDayEnd(date));

    expect(start.getHours()).toBe(0);
    expect(end.getHours()).toBe(0);
    expect(toDateInput(start.toISOString())).toBe(date);
    expect(toDateInput(end.toISOString(), -1)).toBe(date);
  });

  it("are empty for a value that isn't a date", () => {
    expect(toDateInput("garbage")).toBe("");
    expect(toDateInput("", -1)).toBe("");
  });
});
