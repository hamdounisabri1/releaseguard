import { queryOptions } from "@tanstack/react-query";

import { deploymentPollInterval, isActiveStatus } from "@/lib/deployment-status";
import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type Deployment = components["schemas"]["DeploymentItem"];
export type DeploymentPage = components["schemas"]["Page_DeploymentItem_"];
export type DeploymentEvent = components["schemas"]["DeploymentEventOut"];

export type DeploymentFilters = {
  applicationId?: string;
  environmentId?: string;
  releaseId?: string;
  /** The deployments that roll this one back. */
  rollbackOfDeploymentId?: string;
};

const LIST_PAGE_SIZE = 20;

/** Recent deployments, newest first. A filter on another workspace's resource matches nothing. */
export function fetchDeployments(filters: DeploymentFilters): Promise<DeploymentPage> {
  return unwrap(
    api.GET("/api/v1/deployments", {
      params: {
        query: {
          application_id: filters.applicationId,
          environment_id: filters.environmentId,
          release_id: filters.releaseId,
          rollback_of_deployment_id: filters.rollbackOfDeploymentId,
          page_size: LIST_PAGE_SIZE,
        },
      },
    }),
  );
}

/** Refetches while any listed deployment is active, so its status moves without a reload. */
export function deploymentsQueryOptions(filters: DeploymentFilters) {
  return queryOptions({
    queryKey: ["deployments", "list", filters],
    queryFn: () => fetchDeployments(filters),
    refetchInterval: (query) => {
      const active = query.state.data?.items.find((item) => isActiveStatus(item.status));
      return deploymentPollInterval(active?.status);
    },
  });
}

export type DeploymentCreate = components["schemas"]["DeploymentCreate"];

/** One deployment, without its timeline (the "current version" of an environment). */
export function fetchDeployment(deploymentId: string): Promise<Deployment> {
  return unwrap(
    api.GET("/api/v1/deployments/{deployment_id}", {
      params: { path: { deployment_id: deploymentId } },
    }),
  );
}

/**
 * Requests a deployment (Admin, Developer). The Idempotency-Key makes a retry of the same
 * request return the same deployment instead of a second one.
 */
export function requestDeployment(
  body: DeploymentCreate,
  idempotencyKey: string,
): Promise<components["schemas"]["DeploymentOut"]> {
  return unwrap(
    api.POST("/api/v1/deployments", {
      params: { header: { "Idempotency-Key": idempotencyKey } },
      body,
    }),
  );
}

export type DeploymentWithEvents = { deployment: Deployment; events: DeploymentEvent[] };

/** One deployment and its timeline, fetched together so they never disagree. */
export async function fetchDeploymentWithEvents(
  deploymentId: string,
): Promise<DeploymentWithEvents> {
  const path = { params: { path: { deployment_id: deploymentId } } };
  const [deployment, events] = await Promise.all([
    unwrap(api.GET("/api/v1/deployments/{deployment_id}", path)),
    unwrap(api.GET("/api/v1/deployments/{deployment_id}/events", path)),
  ]);
  return { deployment, events };
}

/**
 * Polls while the deployment is Queued, Deploying or Verifying, and stops on any other state.
 * The final poll brings the terminal state and its event together.
 */
export function deploymentQueryOptions(deploymentId: string) {
  return queryOptions({
    queryKey: ["deployments", "detail", deploymentId],
    queryFn: () => fetchDeploymentWithEvents(deploymentId),
    refetchInterval: (query) => deploymentPollInterval(query.state.data?.deployment.status),
  });
}
