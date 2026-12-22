"use client";

import { useQuery } from "@tanstack/react-query";
import { Rocket } from "lucide-react";
import Link from "next/link";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { environmentLabel } from "@/components/environments/environment-labels";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTime } from "@/lib/format";
import { type DeploymentFilters, deploymentsQueryOptions } from "@/services/deployments";

type DeploymentsTableProps = {
  filters: DeploymentFilters;
  emptyDescription: string;
  emptyTitle?: string;
  /** For a list that spans applications. */
  showApplication?: boolean;
  /** Makes each requester a button that narrows the list to them. */
  onActor?: (actorId: string) => void;
  /** The caller pages the list itself, so the "newest N of total" line is left out. */
  paged?: boolean;
};

/**
 * Recent deployments, newest first, each with environment and version next to its status. The
 * list refetches while one of them is active.
 */
export function DeploymentsTable({
  filters,
  emptyDescription,
  emptyTitle = "No deployments yet",
  showApplication = false,
  onActor,
  paged = false,
}: DeploymentsTableProps) {
  const query = useQuery(deploymentsQueryOptions(filters));
  if (query.isPending) return <LoadingState label="Loading deployments…" />;
  // A failed background refetch keeps the loaded data on screen (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  if (query.data.items.length === 0) {
    return <EmptyState icon={Rocket} title={emptyTitle} description={emptyDescription} />;
  }
  return (
    <>
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Version</TableHead>
              {showApplication ? <TableHead>Application</TableHead> : null}
              <TableHead>Environment</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Requested by</TableHead>
              <TableHead className="hidden md:table-cell">Requested</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.items.map((deployment) => {
              const { requested_by: actorId } = deployment;
              // Nobody requested an automatic deployment.
              const requester = deployment.requested_by_name ?? "Policy";
              return (
                <TableRow key={deployment.id}>
                  <TableCell>
                    <Link
                      href={`/deployments/${deployment.id}`}
                      className="font-medium underline-offset-4 hover:underline"
                      aria-label={`${showApplication ? `${deployment.application_name} ` : ""}${deployment.release_version} to ${environmentLabel(deployment.environment_type)}`}
                    >
                      {deployment.release_version}
                    </Link>
                    {deployment.operation_type === "rollback" ? (
                      <span className="ml-2 text-xs text-muted-foreground">rollback</span>
                    ) : null}
                  </TableCell>
                  {showApplication ? <TableCell>{deployment.application_name}</TableCell> : null}
                  <TableCell>{environmentLabel(deployment.environment_type)}</TableCell>
                  <TableCell>
                    <DeploymentStatusBadge status={deployment.status} />
                  </TableCell>
                  <TableCell>
                    {onActor && actorId ? (
                      <button
                        type="button"
                        className="underline-offset-4 hover:underline"
                        onClick={() => onActor(actorId)}
                      >
                        {requester}
                      </button>
                    ) : (
                      requester
                    )}
                  </TableCell>
                  <TableCell className="hidden text-muted-foreground md:table-cell">
                    <time dateTime={deployment.created_at}>
                      {formatDateTime(deployment.created_at)}
                    </time>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
      {!paged && query.data.total > query.data.items.length ? (
        <p className="text-sm text-muted-foreground">
          Showing the newest {query.data.items.length} of {query.data.total} deployments.
        </p>
      ) : null}
    </>
  );
}
