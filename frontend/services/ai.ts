import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type AIAnalysis = components["schemas"]["AIAnalysisOut"];
export type AIReport = components["schemas"]["AIReportOut"];

/** The newest AI failure analysis of a deployment (Viewer and up). */
export function fetchAIAnalysis(deploymentId: string): Promise<AIAnalysis> {
  return unwrap(
    api.GET("/api/v1/deployments/{deployment_id}/ai-analysis", {
      params: { path: { deployment_id: deploymentId } },
    }),
  );
}

/** How often an analysis in progress is refetched. */
export const AI_POLL_MS = 3000;

export function aiAnalysisQueryKey(deploymentId: string) {
  return ["deployments", "ai-analysis", deploymentId] as const;
}

/** Asks for a new analysis (202; the body already has `in_progress=true`). */
export function requestAIAnalysis(deploymentId: string): Promise<AIAnalysis> {
  return unwrap(
    api.POST("/api/v1/deployments/{deployment_id}/ai-analysis", {
      params: { path: { deployment_id: deploymentId } },
    }),
  );
}

export type ReleaseNotesView = components["schemas"]["ReleaseNotesViewOut"];
export type AIReleaseNotes = components["schemas"]["AIReleaseNotesOut"];

/** The newest AI-drafted release notes of a release (Viewer and up). */
export function fetchReleaseNotes(releaseId: string): Promise<ReleaseNotesView> {
  return unwrap(
    api.GET("/api/v1/releases/{release_id}/release-notes", {
      params: { path: { release_id: releaseId } },
    }),
  );
}

export function releaseNotesQueryKey(releaseId: string) {
  return ["releases", "ai-release-notes", releaseId] as const;
}

/** Asks for a new draft (202; the body already has `in_progress=true`). */
export function requestReleaseNotes(releaseId: string): Promise<ReleaseNotesView> {
  return unwrap(
    api.POST("/api/v1/releases/{release_id}/release-notes", {
      params: { path: { release_id: releaseId } },
    }),
  );
}

export function releaseNotesQueryOptions(releaseId: string) {
  return queryOptions({
    queryKey: releaseNotesQueryKey(releaseId),
    queryFn: () => fetchReleaseNotes(releaseId),
    // Never poll when AI is off: a queued job would wait in `pending` for good.
    refetchInterval: (query) =>
      query.state.data?.enabled && query.state.data.in_progress ? AI_POLL_MS : false,
  });
}

export function aiAnalysisQueryOptions(deploymentId: string) {
  return queryOptions({
    queryKey: aiAnalysisQueryKey(deploymentId),
    queryFn: () => fetchAIAnalysis(deploymentId),
    // Never poll when AI is off: a queued job would wait in `pending` for good.
    refetchInterval: (query) =>
      query.state.data?.enabled && query.state.data.in_progress ? AI_POLL_MS : false,
  });
}
