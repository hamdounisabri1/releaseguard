"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleAlert, Loader2, Rocket } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { byPromotionOrder, environmentLabel } from "@/components/environments/environment-labels";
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
import { type Environment, applicationEnvironmentsQueryOptions } from "@/services/applications";
import {
  deploymentsQueryOptions,
  fetchDeployment,
  fetchDeployments,
  requestDeployment,
} from "@/services/deployments";
import type { Release } from "@/services/releases";

const REASON_MAX = 500;

export function requestErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 403)
    return "Your role in this workspace doesn't allow requesting deployments.";
  if (error.status === 404) return "This release or environment no longer exists.";
  if (error.status === 409 || error.status === 422) return error.message;
  return "The deployment couldn't be requested. Try again in a moment.";
}

function Evidence({ release, environment }: { release: Release; environment: Environment }) {
  const isProduction = environment.environment_type === "production";
  const { policy } = environment;
  const environments = useQuery(applicationEnvironmentsQueryOptions(release.application_id));
  const current = useQuery({
    queryKey: ["deployments", "detail", environment.current_deployment_id, "summary"],
    queryFn: () => fetchDeployment(environment.current_deployment_id as string),
    enabled: isProduction && environment.current_deployment_id !== null,
  });
  const stagingId =
    policy.promote_from_environment_id ??
    environments.data?.find((item) => item.environment_type === "staging")?.id;
  const releaseDeployments = useQuery({
    ...deploymentsQueryOptions({ releaseId: release.id }),
    enabled: isProduction,
  });

  let currentText: React.ReactNode = "Nothing deployed yet";
  if (environment.current_deployment_id !== null) {
    currentText = current.data ? current.data.release_version : "Loading…";
  }

  const stagingRuns = (releaseDeployments.data?.items ?? []).filter(
    (item) => item.environment_id === stagingId,
  );
  const succeeded = stagingRuns.find((item) => item.status === "succeeded");

  return (
    <div className="flex flex-col gap-3 rounded-lg border p-3 text-sm">
      {isProduction && (
        <>
          <p>
            Current version: <strong>{currentText}</strong> → target version:{" "}
            <strong>{release.version}</strong>
          </p>
          <div>
            {releaseDeployments.isPending || (stagingId === undefined && environments.isPending) ? (
              <span className="text-muted-foreground">Checking the staging result…</span>
            ) : succeeded ? (
              <p>
                Staging result: <DeploymentStatusBadge status="succeeded" />{" "}
                <time dateTime={succeeded.finished_at ?? succeeded.created_at}>
                  {formatDateTime(succeeded.finished_at ?? succeeded.created_at)}
                </time>{" "}
                <Link href={`/deployments/${succeeded.id}`} className="underline">
                  View staging deployment
                </Link>
              </p>
            ) : (
              <p className="text-amber-800 dark:text-amber-300">
                This release has no succeeded staging deployment. The request will be refused until
                it succeeds there.
              </p>
            )}
          </div>
        </>
      )}
      {policy.requires_approval ? (
        <p>
          Needs {policy.min_approvals} approval{policy.min_approvals === 1 ? "" : "s"} before it is
          queued.
        </p>
      ) : (
        <p className="text-muted-foreground">No approval needed: it is queued right away.</p>
      )}
    </div>
  );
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

/** "Request deployment" with the evidence a person needs to confirm it (production especially). */
export function RequestDeploymentDialog({ release }: { release: Release }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [environmentId, setEnvironmentId] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [key, setKey] = useState("");
  const environments = useQuery({
    ...applicationEnvironmentsQueryOptions(release.application_id),
    enabled: open,
  });
  const request = useMutation({
    mutationFn: (environment: string) =>
      requestDeployment(
        { release_id: release.id, environment_id: environment, reason: reason.trim() || null },
        key,
      ),
    onSuccess: async (deployment) => {
      await queryClient.invalidateQueries({ queryKey: ["deployments"] });
      setOpen(false);
      router.push(`/deployments/${deployment.id}`);
    },
  });

  const sorted = [...(environments.data ?? [])].sort(byPromotionOrder);
  const chosen = sorted.find((item) => item.id === environmentId);
  const error = request.error instanceof ApiError ? request.error : null;
  const busy = error?.status === 409 && error.code === "environment_busy";

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) {
          setKey(crypto.randomUUID());
          setEnvironmentId(null);
          setReason("");
        }
        request.reset();
      }}
    >
      <DialogTrigger asChild>
        <Button size="sm">
          <Rocket aria-hidden="true" />
          Request deployment
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Request deployment of {release.version}</DialogTitle>
          <DialogDescription>
            Choose the environment. The image is deployed by its digest.
          </DialogDescription>
        </DialogHeader>
        <dl className="grid gap-2 text-sm">
          <div>
            <dt className="text-xs text-muted-foreground">Commit</dt>
            <dd className="font-mono text-xs break-all">{release.commit_sha}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Image digest</dt>
            <dd className="font-mono text-xs break-all">{release.image_digest}</dd>
          </div>
        </dl>
        {environments.isPending ? (
          <p className="text-sm text-muted-foreground">Loading environments…</p>
        ) : environments.data === undefined ? (
          <p role="alert" className="text-sm text-destructive">
            The environments couldn&apos;t be loaded. Close the dialog and try again.
          </p>
        ) : (
          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-sm font-medium">Environment</legend>
            {sorted.map((item) => (
              <label key={item.id} className="flex items-center gap-2 text-sm">
                <input
                  type="radio"
                  name="environment"
                  value={item.id}
                  checked={environmentId === item.id}
                  onChange={() => {
                    setEnvironmentId(item.id);
                    // A different body needs a different key, or a retry would replay the first answer.
                    setKey(crypto.randomUUID());
                    request.reset();
                  }}
                />
                {environmentLabel(item.environment_type)}
              </label>
            ))}
          </fieldset>
        )}
        {chosen && <Evidence release={release} environment={chosen} />}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="deployment-reason">Reason (optional)</Label>
          <Textarea
            id="deployment-reason"
            maxLength={REASON_MAX}
            value={reason}
            onChange={(event) => {
              setReason(event.target.value);
              setKey(crypto.randomUUID());
            }}
          />
        </div>
        {request.isError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive"
          >
            <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <span className="flex flex-col gap-1">
              <span>{requestErrorMessage(request.error)}</span>
              {busy && chosen && <BusyLink environmentId={chosen.id} />}
            </span>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)} disabled={request.isPending}>
            Cancel
          </Button>
          <Button
            disabled={!chosen || request.isPending}
            onClick={() => chosen && request.mutate(chosen.id)}
          >
            {request.isPending && <Loader2 aria-hidden="true" className="animate-spin" />}
            Request deployment
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
