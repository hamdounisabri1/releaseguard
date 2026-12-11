"use client";

import { useQuery } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { useEffect, useRef } from "react";

import { HealthChecksTable } from "@/components/environments/health-checks-table";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import {
  type DeploymentStatus,
  deploymentPollInterval,
  isActiveStatus,
} from "@/lib/deployment-status";
import { healthChecksQueryOptions } from "@/services/environments";

/** The verification checks made for one deployment, refreshed while it is still active. */
export function DeploymentHealthChecks({
  environmentId,
  deploymentId,
  status,
}: {
  environmentId: string;
  deploymentId: string;
  status: DeploymentStatus;
}) {
  // Scheduled checks carry the environment's current deployment id too, so ask for verification only.
  const query = useQuery(
    healthChecksQueryOptions(environmentId, {
      deploymentId,
      kind: "verification",
      refetchInterval: deploymentPollInterval(status),
    }),
  );
  const { refetch } = query;
  // The poll stops once the status is terminal; fetch once more so the decisive check is shown.
  const previous = useRef(status);
  useEffect(() => {
    const wasActive = isActiveStatus(previous.current);
    previous.current = status;
    if (wasActive && !isActiveStatus(status)) void refetch();
  }, [status, refetch]);
  if (query.isPending) return <LoadingState label="Loading health checks…" />;
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  if (query.data.length === 0) {
    return (
      <EmptyState
        icon={Activity}
        title="No health checks for this deployment"
        description="Checks appear here while a deployment is being verified."
      />
    );
  }
  return <HealthChecksTable checks={query.data} />;
}
