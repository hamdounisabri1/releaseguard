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

export function aiAnalysisQueryOptions(deploymentId: string) {
  return queryOptions({
    queryKey: ["deployments", "ai-analysis", deploymentId],
    queryFn: () => fetchAIAnalysis(deploymentId),
  });
}
