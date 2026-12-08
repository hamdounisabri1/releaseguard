"use client";

import { useQuery } from "@tanstack/react-query";
import { ScrollText } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTime } from "@/lib/format";
import { type AuditLog, auditLogsQueryOptions } from "@/services/audit";

export function actorLabel(log: AuditLog): string {
  if (log.actor_name) return log.actor_name;
  return log.actor_type === "ci" ? "CI" : log.actor_type === "system" ? "System" : "Unknown user";
}

/** A short `key: value` line of the scalar details; nested values are left out. */
export function detailsLine(details: AuditLog["details"]): string {
  return Object.entries(details)
    .filter(([, value]) => ["string", "number", "boolean"].includes(typeof value))
    .map(([key, value]) => `${key}: ${String(value)}`)
    .join(", ");
}

/** The audit trail with filters kept in the URL (`target_type`, `target_id`, `actor`, `page`). */
export function AuditLogTable() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const targetType = params.get("target_type") ?? undefined;
  const targetId = params.get("target_id") ?? undefined;
  const actor = params.get("actor") ?? undefined;
  const page = Math.max(1, Number(params.get("page")) || 1);
  const query = useQuery(auditLogsQueryOptions({ targetType, targetId, actor, page }));

  function go(changes: Record<string, string | null>) {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) next.delete(key);
      else next.set(key, value);
    }
    const search = next.toString();
    router.push(search ? `${pathname}?${search}` : pathname);
  }

  const filtered = Boolean(targetType || targetId || actor);

  if (query.isPending) return <LoadingState label="Loading audit log…" />;
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  const { items, total, page_size: pageSize } = query.data;
  return (
    <>
      {filtered ? (
        <div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => go({ target_type: null, target_id: null, actor: null, page: null })}
          >
            Clear filters
          </Button>
        </div>
      ) : null}
      {items.length === 0 ? (
        <EmptyState
          icon={ScrollText}
          title="No audit entries"
          description={
            total > 0
              ? "This page is past the last entry."
              : filtered
                ? "Nothing matches these filters."
                : "Nothing has been recorded yet."
          }
        />
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Time</TableHead>
                <TableHead>Actor</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>Target</TableHead>
                <TableHead className="hidden md:table-cell">Details</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((log) => (
                <TableRow key={log.id}>
                  <TableCell className="text-muted-foreground">
                    <time dateTime={log.created_at}>{formatDateTime(log.created_at)}</time>
                  </TableCell>
                  <TableCell>
                    {log.actor_id ? (
                      <button
                        type="button"
                        className="underline-offset-4 hover:underline"
                        onClick={() => go({ actor: log.actor_id, page: null })}
                      >
                        {actorLabel(log)}
                      </button>
                    ) : (
                      actorLabel(log)
                    )}
                  </TableCell>
                  <TableCell>
                    <code className="font-mono text-xs">{log.action}</code>
                  </TableCell>
                  <TableCell>
                    {log.target_id ? (
                      <span className="flex flex-col gap-0.5">
                        <button
                          type="button"
                          className="text-left underline-offset-4 hover:underline"
                          onClick={() =>
                            go({
                              target_type: log.target_type,
                              target_id: log.target_id,
                              page: null,
                            })
                          }
                        >
                          {log.target_type}
                        </button>
                        {log.target_type === "deployment" ? (
                          <Link
                            href={`/deployments/${log.target_id}`}
                            className="text-xs text-muted-foreground underline-offset-4 hover:underline"
                          >
                            Open deployment
                          </Link>
                        ) : null}
                      </span>
                    ) : (
                      log.target_type
                    )}
                  </TableCell>
                  <TableCell className="hidden max-w-xs truncate text-xs text-muted-foreground md:table-cell">
                    {detailsLine(log.details)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {total > pageSize ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Button
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => go({ page: String(page - 1) })}
          >
            Previous
          </Button>
          <span>
            Page {page} of {Math.ceil(total / pageSize)}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={page * pageSize >= total}
            onClick={() => go({ page: String(page + 1) })}
          >
            Next
          </Button>
        </div>
      ) : null}
    </>
  );
}
