import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type Release = components["schemas"]["ReleaseOut"];
export type ReleasePage = components["schemas"]["Page_ReleaseOut_"];

/** Releases shown on an application's Releases tab: the newest page. */
const LIST_PAGE_SIZE = 50;

/** An application's releases, newest first; 404 for another workspace's application. */
export function fetchApplicationReleases(applicationId: string): Promise<ReleasePage> {
  return unwrap(
    api.GET("/api/v1/applications/{application_id}/releases", {
      params: { path: { application_id: applicationId }, query: { page_size: LIST_PAGE_SIZE } },
    }),
  );
}

export function applicationReleasesQueryOptions(applicationId: string) {
  return queryOptions({
    queryKey: ["releases", "list", { applicationId }],
    queryFn: () => fetchApplicationReleases(applicationId),
  });
}

/** One release; 404 for an unknown id or another workspace's. */
export function fetchRelease(releaseId: string): Promise<Release> {
  return unwrap(
    api.GET("/api/v1/releases/{release_id}", {
      params: { path: { release_id: releaseId } },
    }),
  );
}

export function releaseQueryOptions(releaseId: string) {
  return queryOptions({
    queryKey: ["releases", "detail", releaseId],
    queryFn: () => fetchRelease(releaseId),
  });
}

/** The first 12 characters of a commit SHA or a digest's hex part. */
export function shortSha(value: string): string {
  return value.replace(/^sha256:/, "").slice(0, 12);
}
