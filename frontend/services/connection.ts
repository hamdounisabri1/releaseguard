import { queryOptions } from "@tanstack/react-query";

import { api, ApiError, unwrap } from "@/services/api";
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

export type SetupPullRequest = components["schemas"]["SetupPullRequestOut"];
export type SetupPullRequestCreate = components["schemas"]["SetupPullRequestCreate"];
export type DeployMethod = components["schemas"]["DeployMethod"];

/** The stored setup pull request, or null when none was requested yet (404). */
export async function fetchSetupPullRequest(
  applicationId: string,
): Promise<SetupPullRequest | null> {
  try {
    return await unwrap(
      api.GET("/api/v1/applications/{application_id}/setup-pr", {
        params: { path: { application_id: applicationId } },
      }),
    );
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

/** Polls every 3 s while the worker is still opening the pull request. */
export function setupPullRequestQueryOptions(applicationId: string) {
  return queryOptions({
    queryKey: [...applicationsQueryKey, "detail", applicationId, "setup-pr"],
    queryFn: () => fetchSetupPullRequest(applicationId),
    refetchInterval: (query) => (query.state.data?.status === "requested" ? 3000 : false),
  });
}

/** Asks for the setup pull request (Admin, Developer); 409 codes say what is missing. */
export function requestSetupPullRequest(
  applicationId: string,
  body: SetupPullRequestCreate,
): Promise<SetupPullRequest> {
  return unwrap(
    api.POST("/api/v1/applications/{application_id}/setup-pr", {
      params: { path: { application_id: applicationId } },
      body,
    }),
  );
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
