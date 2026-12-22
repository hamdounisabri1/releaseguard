"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ApprovalDecision } from "@/components/approvals/approval-decision";
import { environmentLabel } from "@/components/environments/environment-labels";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime, formatDateTimeZone } from "@/lib/format";
import { can } from "@/lib/permissions";
import { type ApprovalItem, approvalsQueryOptions } from "@/services/approvals";
import { meQueryOptions } from "@/services/auth";
import { shortSha } from "@/services/releases";

function ApprovalCard({
  item,
  canDecide,
  now,
}: {
  item: ApprovalItem;
  canDecide: boolean;
  now: number;
}) {
  const expired = new Date(item.approval_expires_at).getTime() <= now;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <h2>
            {item.application_name} · {environmentLabel(item.environment_type)}
          </h2>
          {expired && <Badge variant="outline">Expired</Badge>}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[10rem_1fr]">
          <dt className="text-muted-foreground">Release</dt>
          <dd>
            <Link className="underline" href={`/releases/${item.release_id}`}>
              {item.release_version}
            </Link>
          </dd>
          <dt className="text-muted-foreground">Commit</dt>
          <dd className="font-mono" title={item.commit_sha}>
            {shortSha(item.commit_sha)} <span className="break-all">({item.commit_sha})</span>
          </dd>
          <dt className="text-muted-foreground">Digest</dt>
          <dd className="font-mono break-all">{item.image_digest}</dd>
          <dt className="text-muted-foreground">Promotion</dt>
          <dd>
            {item.promotion === null ? (
              "No promotion rule"
            ) : (
              <Link className="underline" href={`/deployments/${item.promotion.deployment_id}`}>
                Succeeded{" "}
                {item.promotion.finished_at ? formatDateTime(item.promotion.finished_at) : ""}
              </Link>
            )}
          </dd>
          <dt className="text-muted-foreground">Requested by</dt>
          <dd>
            {item.requested_by_name ?? "Unknown"}{" "}
            <time dateTime={item.created_at}>{formatDateTime(item.created_at)}</time>
          </dd>
          {item.reason && (
            <>
              <dt className="text-muted-foreground">Reason</dt>
              <dd>{item.reason}</dd>
            </>
          )}
          <dt className="text-muted-foreground">Approvals</dt>
          <dd>
            {item.approvals} of {item.min_approvals} approvals
          </dd>
          <dt className="text-muted-foreground">Expires</dt>
          <dd>
            <time dateTime={item.approval_expires_at}>
              {formatDateTimeZone(item.approval_expires_at)}
            </time>
          </dd>
        </dl>
        {canDecide && !expired && <ApprovalDecision deploymentId={item.deployment_id} />}
      </CardContent>
    </Card>
  );
}

/** Pending approval requests with their release evidence, and the decision form for approvers. */
export function ApprovalsInbox() {
  const { data: me } = useQuery(meQueryOptions);
  const canDecide = can(me?.role, "decide_approvals");
  const query = useQuery(approvalsQueryOptions());

  if (query.data === undefined) {
    return query.isPending ? (
      <LoadingState label="Loading approvals…" />
    ) : (
      <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
    );
  }
  if (query.data.items.length === 0) {
    return <EmptyState title="No requests waiting" description="Nothing needs a decision now." />;
  }
  return (
    <div className="flex flex-col gap-4">
      {query.data.items.map((item) => (
        <ApprovalCard
          key={item.deployment_id}
          item={item}
          canDecide={canDecide}
          now={query.dataUpdatedAt}
        />
      ))}
    </div>
  );
}
