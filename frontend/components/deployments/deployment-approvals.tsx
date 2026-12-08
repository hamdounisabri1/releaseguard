"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { actorLabel } from "@/components/audit/audit-log-table";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { type DeploymentStatus, deploymentPollInterval } from "@/lib/deployment-status";
import { formatDateTime } from "@/lib/format";
import { auditLogsQueryOptions } from "@/services/audit";

/**
 * Who approved or rejected this deployment, and when (from the audit trail). It polls like the
 * details page while the deployment is active and refetches whenever its status changes, so a
 * decision made elsewhere shows up without a reload.
 */
export function DeploymentApprovals({
  deploymentId,
  gated,
  status,
}: {
  deploymentId: string;
  gated: boolean;
  status: DeploymentStatus;
}) {
  const options = auditLogsQueryOptions({ targetType: "deployment", targetId: deploymentId });
  const query = useQuery({
    ...options,
    queryKey: [...options.queryKey, status],
    refetchInterval: deploymentPollInterval(status),
    // A status change starts a new key: keep the list on screen instead of the loading state.
    placeholderData: keepPreviousData,
  });
  const decisions = query.data?.items.filter((log) => log.action === "deployment.approval_decided");
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Approvals</h2>
        </CardTitle>
      </CardHeader>
      <CardContent>
        {query.isPending ? (
          <LoadingState label="Loading approvals…" />
        ) : decisions === undefined ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : decisions.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {gated ? "No decisions yet" : "No approval needed"}
          </p>
        ) : (
          <ul className="flex flex-col gap-2 text-sm">
            {decisions.map((log) => (
              <li key={log.id}>
                <span className="font-medium">{actorLabel(log)}</span>{" "}
                {log.details.decision === "reject" ? "Rejected" : "Approved"}{" "}
                <time dateTime={log.created_at} className="text-muted-foreground">
                  {formatDateTime(log.created_at)}
                </time>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
