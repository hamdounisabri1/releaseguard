import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type RollbackCandidates = components["schemas"]["RollbackCandidatesOut"];
export type RollbackCandidate = components["schemas"]["RollbackCandidateOut"];
export type RollbackCreate = components["schemas"]["RollbackCreate"];

export function rollbackCandidatesQueryOptions(environmentId: string, enabled = true) {
  return queryOptions({
    queryKey: ["environments", environmentId, "rollback-candidates"],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/environments/{environment_id}/rollback-candidates", {
          params: { path: { environment_id: environmentId } },
        }),
      ),
    enabled,
  });
}

/** Starts a rollback (Admin, Developer): a new deployment of an earlier release, returned at 202. */
export function requestRollback(
  body: RollbackCreate,
): Promise<components["schemas"]["DeploymentOut"]> {
  return unwrap(api.POST("/api/v1/rollbacks", { body }));
}
