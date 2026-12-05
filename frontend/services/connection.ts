import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import { applicationsQueryKey } from "@/services/applications";
import type { components } from "@/types/api";

export type Connection = components["schemas"]["ConnectionOut"];
export type ConnectionItem = components["schemas"]["ConnectionItemOut"];
export type ConnectionItemKey = components["schemas"]["ConnectionItemKey"];

const GUIDE_BASE = "https://github.com/hamdounisabri1/releaseguard/blob/main/";

/** The API's guide links are repository-relative; this makes them open on GitHub. */
export function guideHref(path: string): string {
  return GUIDE_BASE + path.replace(/^\/+/, "");
}

/** How far the application is from connected (Viewer and up). */
export function fetchConnection(applicationId: string): Promise<Connection> {
  return unwrap(
    api.GET("/api/v1/applications/{application_id}/connection", {
      params: { path: { application_id: applicationId } },
    }),
  );
}

/** Polls every 5 s while any item is still pending. */
export function connectionQueryOptions(applicationId: string) {
  return queryOptions({
    queryKey: [...applicationsQueryKey, "detail", applicationId, "connection"],
    queryFn: () => fetchConnection(applicationId),
    refetchInterval: (query) =>
      query.state.data?.items.some((item) => item.status === "pending") ? 5000 : false,
  });
}
