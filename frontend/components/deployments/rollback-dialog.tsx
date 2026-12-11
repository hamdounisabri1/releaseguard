"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleAlert, Loader2, Undo2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { environmentLabel } from "@/components/environments/environment-labels";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { isActiveStatus } from "@/lib/deployment-status";
import { formatDateTime } from "@/lib/format";
import { ApiError } from "@/services/api";
import type { Environment } from "@/services/applications";
import { fetchDeployments } from "@/services/deployments";
import { requestRollback, rollbackCandidatesQueryOptions } from "@/services/rollbacks";

const REASON_MAX = 500;

function shortDigest(digest: string): string {
  return digest.slice(0, 19);
}

function rollbackErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 403) return "Your role in this workspace doesn't allow rolling back.";
  if (error.status === 404) return "This environment or release no longer exists.";
  if (error.status === 409 || error.status === 422) return error.message;
  return "The rollback couldn't be requested. Try again in a moment.";
}

function BusyLink({ environmentId }: { environmentId: string }) {
  const active = useQuery({
    queryKey: ["deployments", "active", environmentId],
    queryFn: async () =>
      (await fetchDeployments({ environmentId })).items.find((item) => isActiveStatus(item.status)),
  });
  if (!active.data) return null;
  return (
    <Link href={`/deployments/${active.data.id}`} className="underline">
      View the active deployment ({active.data.release_version})
    </Link>
  );
}

function pendingDeploymentId(error: ApiError | null): string | null {
  const id = error?.details?.deployment_id;
  return typeof id === "string" ? id : null;
}

/** "Roll back" for one environment: current vs target, a required reason and an explicit confirmation. */
export function RollbackDialog({ environment }: { environment: Environment }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [releaseId, setReleaseId] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const label = environmentLabel(environment.environment_type);
  const candidates = useQuery(rollbackCandidatesQueryOptions(environment.id, open));
  const rollback = useMutation({
    mutationFn: (target: string) =>
      requestRollback({
        environment_id: environment.id,
        release_id: target,
        reason: reason.trim(),
      }),
    onSuccess: async (deployment) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["deployments"] }),
        queryClient.invalidateQueries({ queryKey: ["environments"] }),
        queryClient.invalidateQueries({ queryKey: ["applications"] }),
      ]);
      setOpen(false);
      router.push(`/deployments/${deployment.id}`);
    },
  });

  const data = candidates.data;
  const current = data?.current ?? null;
  const target = data?.items.find((item) => item.release_id === releaseId) ?? null;
  const trimmed = reason.trim();
  const reasonValid = trimmed.length >= 1 && trimmed.length <= REASON_MAX;
  const error = rollback.error instanceof ApiError ? rollback.error : null;
  const pendingId = error?.code === "rollback_pending" ? pendingDeploymentId(error) : null;
  const busy = error?.status === 409 && error.code === "environment_busy";

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // Escape or an outside click must not drop a request that is still in flight.
        if (!next && rollback.isPending) return;
        setOpen(next);
        if (next) {
          setReleaseId(null);
          setReason("");
          setConfirmed(false);
        }
        rollback.reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" aria-label={`Roll back ${label}`}>
          <Undo2 aria-hidden="true" />
          Roll back
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Roll back {label}</DialogTitle>
          <DialogDescription>
            Starts a new deployment of an earlier release, by its digest. The current deployment is
            kept in the history.
          </DialogDescription>
        </DialogHeader>
        {candidates.isPending ? (
          <p className="text-sm text-muted-foreground">Loading rollback targets…</p>
        ) : data === undefined ? (
          <p role="alert" className="text-sm text-destructive">
            The rollback targets couldn&apos;t be loaded. Close the dialog and try again.
          </p>
        ) : current === null ? (
          <p className="text-sm">Nothing to roll back: no current deployment in {label}.</p>
        ) : (
          <>
            <div className="rounded-lg border p-3 text-sm">
              <p className="text-xs text-muted-foreground">Current</p>
              <p className="flex flex-wrap items-center gap-2">
                <strong>{current.version}</strong>
                <DeploymentStatusBadge status={current.status} />
              </p>
              <p className="font-mono text-xs break-all">{current.image_digest}</p>
            </div>
            {data.items.length === 0 ? (
              <p className="text-sm">
                No earlier release succeeded in this environment, so there is nothing to roll back
                to.
              </p>
            ) : (
              <fieldset className="flex flex-col gap-2">
                <legend className="mb-1 text-sm font-medium">Target</legend>
                {data.items.map((item) => (
                  <label key={item.release_id} className="flex items-start gap-2 text-sm">
                    <input
                      type="radio"
                      name="rollback-target"
                      className="mt-1"
                      value={item.release_id}
                      checked={releaseId === item.release_id}
                      onChange={() => {
                        setReleaseId(item.release_id);
                        rollback.reset();
                      }}
                    />
                    <span className="flex flex-col">
                      <span>
                        <strong>{item.version}</strong>{" "}
                        <span className="font-mono text-xs">{shortDigest(item.image_digest)}</span>
                      </span>
                      <span className="text-xs text-muted-foreground">
                        Commit <span className="font-mono">{item.commit_sha.slice(0, 7)}</span>,
                        last succeeded{" "}
                        <time dateTime={item.last_succeeded_at}>
                          {formatDateTime(item.last_succeeded_at)}
                        </time>
                      </span>
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            {data.items.length > 0 && (
              <>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="rollback-reason">Reason (required)</Label>
                  <Textarea
                    id="rollback-reason"
                    maxLength={REASON_MAX}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                  />
                </div>
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={confirmed}
                    onChange={(event) => setConfirmed(event.target.checked)}
                  />
                  <span>
                    Roll {label} back from {current.version} to {target ? target.version : "…"}
                  </span>
                </label>
              </>
            )}
          </>
        )}
        {rollback.isError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive"
          >
            <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <span className="flex flex-col gap-1">
              <span>{rollbackErrorMessage(rollback.error)}</span>
              {busy && <BusyLink environmentId={environment.id} />}
              {pendingId && (
                <Link href={`/deployments/${pendingId}`} className="underline">
                  View the rollback awaiting approval
                </Link>
              )}
            </span>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)} disabled={rollback.isPending}>
            Cancel
          </Button>
          <Button
            disabled={!target || !reasonValid || !confirmed || rollback.isPending}
            onClick={() => target && rollback.mutate(target.release_id)}
          >
            {rollback.isPending && <Loader2 aria-hidden="true" className="animate-spin" />}
            Confirm rollback
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
