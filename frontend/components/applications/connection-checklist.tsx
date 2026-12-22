"use client";

import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ListChecks } from "lucide-react";
import { useState } from "react";

import {
  type CheckResult,
  ChecklistItem,
  itemLabel,
  StatusIcon,
} from "@/components/applications/connection-checklist-item";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { type ConnectionItem, connectionQueryOptions } from "@/services/connection";

const itemId = (item: ConnectionItem) => `${item.key}:${item.environment_id ?? ""}`;

/** The application's connection checklist: progress, what is left, and how to do each step. */
export function ConnectionChecklist({
  applicationId,
  onShowTab,
}: {
  applicationId: string;
  onShowTab?: (tab: string) => void;
}) {
  const query = useQuery(connectionQueryOptions(applicationId));
  const [showDone, setShowDone] = useState(false);
  // Items the user pressed Check on stay open with their new status until the next page load.
  // "error": the refetch failed, so the item was never re-checked (never shown as "Still to do").
  const [checks, setChecks] = useState<Record<string, CheckResult>>({});
  if (query.isPending) return <LoadingState label="Loading connection checklist…" rows={2} />;
  // A failed background refetch keeps the list on screen (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  const { items, complete } = query.data;
  if (items.length === 0) {
    return (
      <EmptyState
        icon={ListChecks}
        title="No checklist yet"
        description="There are no connection steps to show."
        headingLevel="h2"
      />
    );
  }

  const doneCount = items.filter((item) => item.status === "done").length;
  const open = [
    ...items.filter((item) => item.status === "failed"),
    ...items.filter((item) => item.status === "pending"),
  ];
  const checkedDone = items.filter((item) => item.status === "done" && itemId(item) in checks);
  const folded = items.filter((item) => item.status === "done" && !(itemId(item) in checks));
  const check = (item: ConnectionItem) => async () => {
    const result = await query.refetch();
    if (result.isError) {
      setChecks((prev) => ({ ...prev, [itemId(item)]: "error" }));
      return;
    }
    const fresh = result.data?.items.find((i) => itemId(i) === itemId(item));
    if (fresh) setChecks((prev) => ({ ...prev, [itemId(item)]: fresh.status }));
  };

  return (
    <Card>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold">Connection checklist</h2>
          <div className="flex items-center gap-3 text-sm text-muted-foreground">
            {query.dataUpdatedAt ? (
              <span>
                Last checked{" "}
                <time dateTime={new Date(query.dataUpdatedAt).toISOString()}>
                  {formatDateTime(new Date(query.dataUpdatedAt).toISOString())}
                </time>
              </span>
            ) : null}
            <Button
              size="sm"
              variant="outline"
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              Check now
            </Button>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className="text-sm font-medium">
            {doneCount} of {items.length} done
          </span>
          <div
            role="progressbar"
            aria-label="Connection progress"
            aria-valuemin={0}
            aria-valuemax={items.length}
            aria-valuenow={doneCount}
            className="h-2 flex-1 overflow-hidden rounded-full bg-muted"
          >
            <div
              className="h-full bg-emerald-600"
              style={{ width: `${(doneCount / items.length) * 100}%` }}
            />
          </div>
        </div>
        {complete ? (
          <p className="flex items-center gap-2 text-sm">
            <CheckCircle2
              aria-hidden="true"
              className="size-5 text-emerald-600 dark:text-emerald-400"
            />
            Connected: every step is done.
          </p>
        ) : null}
        <ol className="flex flex-col gap-4">
          {[...open, ...checkedDone].map((item) => (
            <ChecklistItem
              key={itemId(item)}
              item={item}
              applicationId={applicationId}
              checked={checks[itemId(item)] ?? null}
              onCheck={check(item)}
              onShowTab={onShowTab}
            />
          ))}
        </ol>
        {folded.length > 0 ? (
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-2 text-sm">
              <span>{folded.length} done</span>
              <Button
                size="sm"
                variant="ghost"
                aria-expanded={showDone}
                onClick={() => setShowDone((v) => !v)}
              >
                {showDone ? "Hide" : "Show"}
              </Button>
            </div>
            {showDone ? (
              <ul className="flex flex-col gap-1">
                {folded.map((item) => (
                  <li
                    key={itemId(item)}
                    data-item={item.key}
                    className="flex items-center gap-2 text-sm"
                  >
                    <StatusIcon status="done" />
                    {itemLabel(item)} <span className="text-muted-foreground">Done</span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
