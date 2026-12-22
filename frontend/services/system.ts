import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type SystemStatus = components["schemas"]["SystemStatusOut"];

export const systemStatusQueryKey = ["system", "status"] as const;

export const SYSTEM_STATUS_POLL_MS = 15_000;

/** The worker, migrations, GitHub App, webhooks and AI state (Admin; 403 for other roles). */
export function fetchSystemStatus(): Promise<SystemStatus> {
  return unwrap(api.GET("/api/v1/system/status"));
}

export function systemStatusQueryOptions() {
  return queryOptions({
    queryKey: systemStatusQueryKey,
    queryFn: fetchSystemStatus,
    refetchInterval: SYSTEM_STATUS_POLL_MS,
  });
}
