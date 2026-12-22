import { keepPreviousData, queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type DashboardSummary = components["schemas"]["DashboardSummaryOut"];
export type DashboardMatrixRow = components["schemas"]["MatrixApplication"];

export const DASHBOARD_RANGES = [7, 30, 90] as const;
export type DashboardRange = (typeof DASHBOARD_RANGES)[number];

const DAY_MS = 24 * 60 * 60 * 1000;

/** The summary of the last `days` days, up to now (the API's default `to`). */
export function fetchDashboard(days: DashboardRange): Promise<DashboardSummary> {
  const from = new Date(Date.now() - days * DAY_MS).toISOString();
  return unwrap(api.GET("/api/v1/dashboard/summary", { params: { query: { from } } }));
}

export function dashboardQueryOptions(days: DashboardRange) {
  return queryOptions({
    // Under "deployments", so whatever invalidates those refreshes the dashboard too.
    queryKey: ["deployments", "dashboard", days] as const,
    queryFn: () => fetchDashboard(days),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  });
}
