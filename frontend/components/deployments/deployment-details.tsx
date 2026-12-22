"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ExternalLink } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { AIAnalysisPanel } from "@/components/deployments/ai-analysis-panel";
import { DeploymentApprovals } from "@/components/deployments/deployment-approvals";
import { DeploymentHealthChecks } from "@/components/deployments/deployment-health-checks";
import { DeploymentRollbackLinks } from "@/components/deployments/deployment-rollback-links";
import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { DeploymentTimeline } from "@/components/deployments/deployment-timeline";
import { environmentLabel } from "@/components/environments/environment-labels";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { isActiveStatus } from "@/lib/deployment-status";
import { formatDateTime } from "@/lib/format";
import { isUuid } from "@/lib/ids";
import { ApiError } from "@/services/api";
import { type Deployment, deploymentQueryOptions } from "@/services/deployments";

const ERROR_LABELS: Record<NonNullable<Deployment["error_code"]>, string> = {
  dispatch_failed: "The deploy workflow couldn't be started",
  run_failed: "The deploy workflow failed",
  run_cancelled: "The deploy workflow was cancelled",
  run_not_found: "GitHub never reported the deploy run",
};

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm break-words">{children}</dd>
    </div>
  );
}

function When({ iso }: { iso: string | null }) {
  return iso ? (
    <time dateTime={iso}>{formatDateTime(iso)}</time>
  ) : (
    <span className="text-muted-foreground">Not yet</span>
  );
}

function FailureAlert({ deployment }: { deployment: Deployment }) {
  if (!deployment.error_code) return null;
  return (
    <div
      role="alert"
      className="flex flex-col gap-1 rounded-lg border border-red-600/30 bg-red-600/5 p-4 text-sm"
    >
      <p className="font-medium">
        {Object.hasOwn(ERROR_LABELS, deployment.error_code)
          ? ERROR_LABELS[deployment.error_code]
          : "The deployment failed"}
      </p>
      {deployment.error_summary ? <p>{deployment.error_summary}</p> : null}
      <p className="text-xs text-muted-foreground">
        Error code <code className="font-mono">{deployment.error_code}</code>
      </p>
    </div>
  );
}

const NOT_FOUND = new ApiError(404, "not_found", "This deployment doesn't exist.");

/**
 * One deployment: status with environment and version, failure, workflow run and the state
 * timeline. Refreshes every few seconds while Queued, Deploying or Verifying.
 */
export function DeploymentDetails() {
  const { deploymentId } = useParams<{ deploymentId: string }>();
  const valid = isUuid(deploymentId);
  const query = useQuery({ ...deploymentQueryOptions(deploymentId), enabled: valid });

  if (!valid) return <ApiErrorState error={NOT_FOUND} />;

  if (query.isPending) return <LoadingState label="Loading deployment…" />;
  // A failed background refetch keeps the loaded page on screen (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }

  const { deployment, events } = query.data;
  const environment = environmentLabel(deployment.environment_type);
  const gated =
    deployment.status === "awaiting_approval" ||
    events.some(
      (e) => e.from_status === "awaiting_approval" || e.to_status === "awaiting_approval",
    );
  return (
    <>
      <div>
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link href={`/applications/${deployment.application_id}`}>
            <ArrowLeft aria-hidden="true" />
            {deployment.application_name}
          </Link>
        </Button>
      </div>
      <section className="flex flex-col gap-1">
        <h1 className="flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight">
          <span className="break-words">
            {deployment.operation_type === "rollback" ? "Rollback" : "Deploy"}{" "}
            <Link
              href={`/releases/${deployment.release_id}`}
              className="underline-offset-4 hover:underline"
            >
              {deployment.release_version}
            </Link>{" "}
            to {environment}
          </span>
          <DeploymentStatusBadge status={deployment.status} />
        </h1>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {isActiveStatus(deployment.status)
            ? "In progress: this page updates by itself."
            : `Requested ${formatDateTime(deployment.created_at)}`}
        </p>
        <DeploymentRollbackLinks
          deploymentId={deployment.id}
          rollbackOfDeploymentId={deployment.rollback_of_deployment_id}
        />
      </section>
      <FailureAlert deployment={deployment} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>
              <h2>Details</h2>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-3 sm:grid-cols-2">
              <Field label="Application">{deployment.application_name}</Field>
              <Field label="Environment">{environment}</Field>
              <Field label="Version">{deployment.release_version}</Field>
              <Field label="Reason">
                {deployment.reason ?? <span className="text-muted-foreground">None given</span>}
              </Field>
              <Field label="Requested">
                <When iso={deployment.created_at} />
              </Field>
              <Field label="Dispatched">
                <When iso={deployment.dispatched_at} />
              </Field>
              <Field label="Finished">
                <When iso={deployment.finished_at} />
              </Field>
              <Field label="Workflow run">
                {deployment.workflow_url ? (
                  <a
                    href={deployment.workflow_url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  >
                    Run {deployment.workflow_run_id}
                    <ExternalLink aria-hidden="true" className="size-3" />
                    <span className="sr-only">(opens GitHub in a new tab)</span>
                  </a>
                ) : (
                  <span className="text-muted-foreground">Not dispatched yet</span>
                )}
              </Field>
            </dl>
          </CardContent>
        </Card>
        <DeploymentApprovals
          deploymentId={deployment.id}
          gated={gated}
          status={deployment.status}
        />
        <Card>
          <Tabs defaultValue="timeline">
            <CardHeader>
              <TabsList>
                <TabsTrigger value="timeline">Timeline</TabsTrigger>
                <TabsTrigger value="health-checks">Health checks</TabsTrigger>
              </TabsList>
            </CardHeader>
            <CardContent>
              <TabsContent value="timeline">
                <DeploymentTimeline events={events} />
              </TabsContent>
              <TabsContent value="health-checks">
                <DeploymentHealthChecks
                  environmentId={deployment.environment_id}
                  deploymentId={deployment.id}
                  status={deployment.status}
                />
              </TabsContent>
            </CardContent>
          </Tabs>
        </Card>
      </div>
      {deployment.status === "failed" || deployment.status === "unhealthy" ? (
        <AIAnalysisPanel deploymentId={deployment.id} />
      ) : null}
      <div>
        <Button asChild variant="outline" size="sm">
          <Link href={`/audit?target_type=deployment&target_id=${deployment.id}`}>
            View audit log
          </Link>
        </Button>
      </div>
    </>
  );
}
