"use client";

import { queryOptions, useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { environmentLabel } from "@/components/environments/environment-labels";
import { fetchDeployment, fetchDeployments } from "@/services/deployments";

function originalQueryOptions(deploymentId: string) {
  return queryOptions({
    queryKey: ["deployments", "rollback-original", deploymentId] as const,
    queryFn: () => fetchDeployment(deploymentId),
  });
}

function rollbacksQueryOptions(deploymentId: string) {
  return queryOptions({
    queryKey: ["deployments", "rolled-back-by", deploymentId] as const,
    queryFn: () => fetchDeployments({ rollbackOfDeploymentId: deploymentId }),
  });
}

/**
 * The link from a rollback to the deployment it replaced ("Rollback of 1.4.0") and from a
 * deployment to the rollbacks made from it ("Rolled back by 1.3.0", with their status). A failed
 * lookup shows nothing: these links are a convenience, the deployment's own page still works.
 */
export function DeploymentRollbackLinks({
  deploymentId,
  rollbackOfDeploymentId,
}: {
  deploymentId: string;
  rollbackOfDeploymentId: string | null;
}) {
  const original = useQuery({
    ...originalQueryOptions(rollbackOfDeploymentId ?? ""),
    enabled: rollbackOfDeploymentId !== null,
  });
  const rollbacks = useQuery(rollbacksQueryOptions(deploymentId));
  const replacements = rollbacks.data?.items ?? [];

  if (rollbackOfDeploymentId === null && replacements.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1 text-sm" aria-label="Related deployments">
      {rollbackOfDeploymentId !== null ? (
        <li>
          Rollback of{" "}
          <Link
            href={`/deployments/${rollbackOfDeploymentId}`}
            className="font-medium underline underline-offset-4"
          >
            {original.data
              ? `${original.data.release_version} (${environmentLabel(original.data.environment_type)})`
              : "the replaced deployment"}
          </Link>
          {original.data ? (
            <>
              {" "}
              <DeploymentStatusBadge status={original.data.status} />
            </>
          ) : null}
        </li>
      ) : null}
      {replacements.map((rollback) => (
        <li key={rollback.id}>
          Rolled back by{" "}
          <Link
            href={`/deployments/${rollback.id}`}
            className="font-medium underline underline-offset-4"
          >
            {rollback.release_version}
          </Link>{" "}
          <DeploymentStatusBadge status={rollback.status} />
        </li>
      ))}
    </ul>
  );
}
