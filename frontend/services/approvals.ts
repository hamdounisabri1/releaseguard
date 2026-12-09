import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type ApprovalItem = components["schemas"]["ApprovalItem"];
export type ApprovalPage = components["schemas"]["Page_ApprovalItem_"];
export type DecisionResult = components["schemas"]["DecisionResult"];
export type DecisionBody = components["schemas"]["DecisionCreate"];

export const approvalsQueryKey = ["approvals"] as const;

/** Requests waiting for a decision (the API leaves expired ones out). */
export function fetchApprovals(): Promise<ApprovalPage> {
  return unwrap(
    api.GET("/api/v1/approvals", { params: { query: { status: "pending", page_size: 100 } } }),
  );
}

export function approvalsQueryOptions() {
  return queryOptions({
    queryKey: approvalsQueryKey,
    queryFn: fetchApprovals,
    refetchInterval: 30_000,
  });
}

export function decideDeployment(
  deploymentId: string,
  body: DecisionBody,
): Promise<DecisionResult> {
  return unwrap(
    api.POST("/api/v1/deployments/{deployment_id}/decisions", {
      params: { path: { deployment_id: deploymentId } },
      body,
    }),
  );
}
