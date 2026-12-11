"use client";

import { queryOptions, useQueries, useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, Layers } from "lucide-react";
import Link from "next/link";

import { RollbackDialog } from "@/components/deployments/rollback-dialog";
import {
  byPromotionOrder,
  environmentLabel,
  HealthBadge,
} from "@/components/environments/environment-labels";
import { HealthChecksTable } from "@/components/environments/health-checks-table";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";
import { meQueryOptions } from "@/services/auth";
import { applicationEnvironmentsQueryOptions, type Environment } from "@/services/applications";
import { fetchDeployment } from "@/services/deployments";
import { healthChecksQueryOptions } from "@/services/environments";

function Setting({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

/** The version of the environment's current deployment (shared by the card and the comparison). */
function currentDeploymentQueryOptions(deploymentId: string | null) {
  return queryOptions({
    queryKey: ["deployments", "item", deploymentId],
    queryFn: () => fetchDeployment(deploymentId as string),
    enabled: deploymentId !== null,
  });
}

function CurrentRelease({ environment: env }: { environment: Environment }) {
  const query = useQuery(currentDeploymentQueryOptions(env.current_deployment_id));
  if (env.current_deployment_id === null) {
    return <span className="text-muted-foreground">None yet</span>;
  }
  if (query.data === undefined) {
    return (
      <span className="text-muted-foreground">
        {query.isError ? "Couldn't load the version" : "Loading…"}
      </span>
    );
  }
  return (
    <Link
      href={`/deployments/${env.current_deployment_id}`}
      className="font-mono text-xs underline underline-offset-2"
    >
      {query.data.release_version}
    </Link>
  );
}

function RecentChecks({ environmentId }: { environmentId: string }) {
  const query = useQuery(healthChecksQueryOptions(environmentId, { limit: 10 }));
  let body: React.ReactNode;
  if (query.isPending) {
    body = <LoadingState label="Loading checks…" />;
  } else if (query.data === undefined) {
    body = <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  } else if (query.data.length === 0) {
    body = (
      <EmptyState
        icon={Activity}
        title="No checks yet"
        description="Results appear here once the environment has been checked."
      />
    );
  } else {
    body = <HealthChecksTable checks={query.data} />;
  }
  return (
    <section className="mt-4 flex flex-col gap-2" aria-label="Recent checks">
      <h4 className="text-sm font-medium">Recent checks</h4>
      {body}
    </section>
  );
}

/** Current version per environment in promotion order, saying where it differs from the previous. */
function VersionComparison({ environments }: { environments: Environment[] }) {
  const results = useQueries({
    queries: environments.map((env) => currentDeploymentQueryOptions(env.current_deployment_id)),
  });
  const versions = environments.map((env, index) =>
    env.current_deployment_id === null
      ? null
      : (results[index]?.data?.release_version ?? undefined),
  );
  return (
    <Card>
      <CardHeader>
        <CardTitle>Versions</CardTitle>
      </CardHeader>
      <CardContent>
        <ol className="flex flex-wrap items-start gap-x-3 gap-y-2" aria-label="Versions">
          {environments.map((env, index) => {
            const version = versions[index];
            const previous = index > 0 ? versions[index - 1] : undefined;
            const differs =
              typeof version === "string" && typeof previous === "string" && version !== previous;
            return (
              <li key={env.id} className="flex items-start gap-3">
                {index > 0 ? (
                  <ArrowRight className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
                ) : null}
                <div className="flex flex-col gap-0.5">
                  <span className="text-xs text-muted-foreground">
                    {environmentLabel(env.environment_type)}
                  </span>
                  <span className="font-mono text-sm">
                    {version === null ? "None yet" : (version ?? "…")}
                  </span>
                  {differs ? (
                    <span className="text-xs text-amber-800 dark:text-amber-300">
                      Differs from {environmentLabel(environments[index - 1].environment_type)}
                    </span>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ol>
      </CardContent>
    </Card>
  );
}

type EnvironmentCardProps = {
  /** An archived application's backend answers 409 `application_archived`, so no rollback. */
  archived?: boolean;
  environment: Environment;
  /** Shown in the card header, e.g. the "Configure" link for Admins. */
  action?: React.ReactNode;
};

function EnvironmentCard({ environment: env, action, archived }: EnvironmentCardProps) {
  const { data: me } = useQuery(meQueryOptions);
  // UX only: the backend refuses a role without the capability.
  const canRollBack =
    !archived &&
    me !== undefined &&
    can(me.role, "initiate_rollbacks") &&
    env.current_deployment_id !== null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h3 className="flex items-center gap-2">
            {environmentLabel(env.environment_type)}
            <HealthBadge status={env.health_status} />
          </h3>
        </CardTitle>
        {action || canRollBack ? (
          <CardAction className="flex items-center gap-2">
            {canRollBack ? <RollbackDialog environment={env} /> : null}
            {action}
          </CardAction>
        ) : null}
      </CardHeader>
      <CardContent>
        <dl className="grid gap-3 sm:grid-cols-2">
          <Setting label="Health URL">
            {env.health_url ? (
              <span className="font-mono text-xs break-all">{env.health_url}</span>
            ) : (
              <span className="text-muted-foreground">Not set</span>
            )}
          </Setting>
          <Setting label="Expected status">{env.expected_status}</Setting>
          <Setting label="Check every">{env.check_interval_seconds} s</Setting>
          <Setting label="Timeout">{env.timeout_ms} ms</Setting>
          <Setting label="Unhealthy after">
            {env.failure_threshold} failed {env.failure_threshold === 1 ? "check" : "checks"}
          </Setting>
          <Setting label="Verified after">
            {env.verify_successes} healthy {env.verify_successes === 1 ? "check" : "checks"} within{" "}
            {env.verify_timeout_seconds} s
          </Setting>
          <Setting label="Approval">
            {env.policy.requires_approval ? "Required" : "Not required"}
          </Setting>
          <Setting label="Last checked">
            {env.last_checked_at ? (
              <time dateTime={env.last_checked_at}>{formatDateTime(env.last_checked_at)}</time>
            ) : (
              <span className="text-muted-foreground">Never</span>
            )}
          </Setting>
          <Setting label="Current release">
            <CurrentRelease environment={env} />
          </Setting>
        </dl>
        <RecentChecks environmentId={env.id} />
      </CardContent>
    </Card>
  );
}

type EnvironmentsTabProps = {
  applicationId: string;
  /** Per-environment header action (rendered only for roles that may use it). */
  renderAction?: (environment: Environment) => React.ReactNode;
  /** The application is archived: no "Roll back" (the same condition that hides "Configure"). */
  archived?: boolean;
};

/** The application's three environments with their health-check settings and health. */
export function EnvironmentsTab({ applicationId, renderAction, archived }: EnvironmentsTabProps) {
  const query = useQuery(applicationEnvironmentsQueryOptions(applicationId));
  if (query.isPending) return <LoadingState label="Loading environments…" />;
  // A failed background refetch keeps the loaded data on screen (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  if (query.data.length === 0) {
    return (
      <EmptyState
        icon={Layers}
        title="No environments"
        description="This application has no environments."
      />
    );
  }
  const environments = [...query.data].sort(byPromotionOrder);
  return (
    <div className="flex flex-col gap-4">
      <VersionComparison environments={environments} />
      <div className="grid gap-4 lg:grid-cols-3">
        {environments.map((env) => (
          <EnvironmentCard
            key={env.id}
            environment={env}
            action={renderAction?.(env)}
            archived={archived}
          />
        ))}
      </div>
    </div>
  );
}
