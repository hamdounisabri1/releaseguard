"use client";

import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ExternalLink, ListChecks, Loader2, XCircle } from "lucide-react";

import { environmentLabel } from "@/components/environments/environment-labels";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Card, CardContent } from "@/components/ui/card";
import {
  type ConnectionItem,
  type ConnectionItemKey,
  connectionQueryOptions,
  guideHref,
} from "@/services/connection";

const LABELS: Record<ConnectionItemKey, string> = {
  github_app: "GitHub App connected",
  repository_listed: "Repository visible to the App",
  repository_id: "Repository linked",
  setup_pull_request: "Setup pull request merged",
  first_release: "First release registered",
  first_deployment: "First deployment",
  health_url: "Health URL tested",
};

const STATUS_TEXT = { done: "Done", pending: "Pending", failed: "Failed" } as const;

function StatusIcon({ status }: { status: ConnectionItem["status"] }) {
  if (status === "done") {
    return <CheckCircle2 aria-hidden="true" className="size-5 text-green-600" />;
  }
  if (status === "failed") {
    return <XCircle aria-hidden="true" className="size-5 text-red-600" />;
  }
  return <Loader2 aria-hidden="true" className="size-5 animate-spin text-muted-foreground" />;
}

function ChecklistItem({ item }: { item: ConnectionItem }) {
  const needsFix = item.status !== "done" && item.fix_hint;
  const body = (
    <>
      <p className="text-sm text-muted-foreground">{item.detail}</p>
      {needsFix ? (
        <p className="text-sm">
          {item.fix_hint}
          {item.guide_url ? (
            <>
              {" "}
              <a
                href={guideHref(item.guide_url)}
                target="_blank"
                rel="noreferrer noopener"
                className="inline-flex items-center gap-1 underline underline-offset-4"
              >
                Read the guide step
                <ExternalLink aria-hidden="true" className="size-3" />
                <span className="sr-only">(opens GitHub in a new tab)</span>
              </a>
            </>
          ) : null}
        </p>
      ) : null}
    </>
  );
  return (
    <li className="flex gap-3">
      <span className="mt-0.5">
        <StatusIcon status={item.status} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="text-sm font-medium">
          {LABELS[item.key]}
          {item.environment_type
            ? ` (${environmentLabel(item.environment_type as Parameters<typeof environmentLabel>[0])})`
            : ""}{" "}
          <span className="font-normal">({STATUS_TEXT[item.status]})</span>
        </p>
        {item.status === "failed" ? (
          <div role="alert" className="flex flex-col gap-1 rounded-md border border-red-600/40 p-2">
            {body}
          </div>
        ) : (
          body
        )}
      </div>
    </li>
  );
}

/** The application's connection checklist: green as each step happens, the fix for each red one. */
export function ConnectionChecklist({ applicationId }: { applicationId: string }) {
  const query = useQuery(connectionQueryOptions(applicationId));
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
  return (
    <Card>
      <CardContent className="flex flex-col gap-3">
        <h2 className="text-base font-semibold">Connection checklist</h2>
        {complete ? (
          <p className="flex items-center gap-2 text-sm">
            <CheckCircle2 aria-hidden="true" className="size-5 text-green-600" />
            Connected: every step is done.
          </p>
        ) : null}
        <ol className="flex flex-col gap-3">
          {items.map((item) => (
            <ChecklistItem key={`${item.key}:${item.environment_id ?? ""}`} item={item} />
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}
