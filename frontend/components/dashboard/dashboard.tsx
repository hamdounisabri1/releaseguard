"use client";

import { useQuery } from "@tanstack/react-query";
import { Boxes } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { environmentLabel, HealthBadge } from "@/components/environments/environment-labels";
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
import { formatDateTime, formatDateTimeZone } from "@/lib/format";
import {
  DASHBOARD_RANGES,
  dashboardQueryOptions,
  type DashboardMatrixRow,
  type DashboardRange,
  type DashboardSummary,
} from "@/services/dashboard";

const ENVIRONMENTS = ["development", "staging", "production"] as const;
const PERCENT = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });

/** Summary cards, the application by environment matrix and what needs attention. */
export function Dashboard() {
  const [days, setDays] = useState<DashboardRange>(30);
  const query = useQuery(dashboardQueryOptions(days));

  return (
    <div className="flex flex-col gap-6">
      {/* Outside the loading and error states, so another range can always be picked. */}
      <div role="group" aria-label="Range" className="flex flex-wrap items-center gap-2">
        {DASHBOARD_RANGES.map((range) => (
          <Button
            key={range}
            size="sm"
            variant={range === days ? "default" : "outline"}
            aria-pressed={range === days}
            onClick={() => setDays(range)}
          >
            {range} days
          </Button>
        ))}
        {query.isPlaceholderData ? (
          <span role="status" className="text-sm text-muted-foreground">
            Updating…
          </span>
        ) : null}
      </div>
      {query.data === undefined ? (
        query.isPending ? (
          <LoadingState label="Loading the dashboard…" rows={4} />
        ) : (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        )
      ) : (
        <Summary summary={query.data} />
      )}
    </div>
  );
}

function Summary({ summary }: { summary: DashboardSummary }) {
  const { counts } = summary;
  // Dead jobs too: a workspace can have one before its first application.
  if (counts.applications === 0 && summary.recent.length === 0 && counts.dead_jobs === 0) {
    return (
      <EmptyState
        icon={Boxes}
        title="Nothing to show yet"
        description="Create an application and register a release to see its deployments here."
        action={
          <Button asChild>
            <Link href="/applications">Go to applications</Link>
          </Button>
        }
      />
    );
  }

  const inRange = (status: "succeeded" | "failed" | "unhealthy") =>
    `/deployments?${new URLSearchParams({ status, from: summary.range_from, to: summary.range_to })}`;

  return (
    <>
      <p className="text-sm text-muted-foreground">
        “In this range” is {formatDateTime(summary.range_from)} to{" "}
        {formatDateTime(summary.range_to)}. “Now” is the current state.
      </p>
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <CountCard label="Applications" value={counts.applications} href="/applications" />
        <CountCard label="Succeeded" value={counts.succeeded} href={inRange("succeeded")} ranged />
        <CountCard label="Failed" value={counts.failed} href={inRange("failed")} ranged />
        <CountCard label="Unhealthy" value={counts.unhealthy} href={inRange("unhealthy")} ranged />
        <CountCard label="Pending approvals" value={counts.pending_approvals} href="/approvals" />
        <CountCard
          label="Unhealthy environments"
          value={counts.unhealthy_environments}
          href="#environments"
        />
        <CountCard label="Dead jobs" value={counts.dead_jobs} href="#dead-jobs" />
        <li className="rounded-lg border p-4">
          <p className="text-sm text-muted-foreground">Success rate · In this range</p>
          <p className="text-2xl font-semibold">
            {summary.success_rate === null ? "No data" : PERCENT.format(summary.success_rate)}
          </p>
          <p className="text-xs text-muted-foreground">
            Operational metric: succeeded ÷ (succeeded + failed + unhealthy).
          </p>
        </li>
      </ul>
      <Panel id="environments" title="Environments">
        <Matrix rows={summary.matrix} />
      </Panel>
      <Panel id="recent" title="Recent activity">
        <Recent items={summary.recent} />
      </Panel>
      <div className="grid gap-6 lg:grid-cols-2">
        <Panel id="pending" title="Pending approvals">
          <Pending items={summary.pending} total={counts.pending_approvals} />
        </Panel>
        <Panel id="failures" title="Failures in this range">
          <Failures items={summary.failures} total={counts.failed + counts.unhealthy} />
        </Panel>
      </div>
      <Panel id="dead-jobs" title="Dead jobs">
        <DeadJobs jobs={summary.dead_jobs} total={counts.dead_jobs} />
      </Panel>
    </>
  );
}

function CountCard(props: { label: string; value: number; href: string; ranged?: boolean }) {
  return (
    <li>
      <Link
        href={props.href}
        aria-label={`${props.label}: ${props.value}`}
        className="block h-full rounded-lg border p-4 hover:bg-muted/50"
      >
        <span className="block text-sm text-muted-foreground">
          {props.label} · {props.ranged ? "In this range" : "Now"}
        </span>
        <span className="block text-2xl font-semibold">{props.value}</span>
      </Link>
    </li>
  );
}

function Panel({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="flex min-w-0 flex-col gap-2">
      <h2 id={`${id}-title`} className="text-lg font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

function Nothing({ children }: { children: React.ReactNode }) {
  return <p className="rounded-lg border p-4 text-sm text-muted-foreground">{children}</p>;
}

function Shown({ shown, total }: { shown: number; total: number }) {
  if (total <= shown) return null;
  return (
    <p className="text-sm text-muted-foreground">
      Showing {shown} of {total}.
    </p>
  );
}

function Matrix({ rows }: { rows: DashboardMatrixRow[] }) {
  if (rows.length === 0) return <Nothing>No active applications.</Nothing>;
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Application</TableHead>
            {ENVIRONMENTS.map((type) => (
              <TableHead key={type}>{environmentLabel(type)}</TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.application_id}>
              <TableCell className="font-medium">
                <Link href={`/applications/${row.application_id}`} className="hover:underline">
                  {row.application_name}
                </Link>
              </TableCell>
              {ENVIRONMENTS.map((type) => {
                const environment = row.environments.find((e) => e.environment_type === type);
                if (!environment) return <TableCell key={type}>—</TableCell>;
                return (
                  <TableCell key={type}>
                    <div className="flex flex-col items-start gap-1">
                      {environment.current_deployment_id ? (
                        <Link
                          href={`/deployments/${environment.current_deployment_id}`}
                          aria-label={`${row.application_name} ${environmentLabel(type)}: ${environment.current_version}`}
                          className="font-medium underline underline-offset-4"
                        >
                          {environment.current_version}
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">None yet</span>
                      )}
                      {environment.current_status ? (
                        <DeploymentStatusBadge status={environment.current_status} />
                      ) : null}
                      <HealthBadge status={environment.health_status} />
                    </div>
                  </TableCell>
                );
              })}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

type Item = DashboardSummary["recent"][number];

function DeploymentLink({ item }: { item: Item }) {
  return (
    <Link
      href={`/deployments/${item.id}`}
      aria-label={`${item.application_name} ${item.release_version} to ${environmentLabel(item.environment_type)}`}
      className="font-medium underline underline-offset-4"
    >
      {item.application_name} {item.release_version}
    </Link>
  );
}

function Recent({ items }: { items: Item[] }) {
  if (items.length === 0) return <Nothing>No deployments yet.</Nothing>;
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Status</TableHead>
            <TableHead>Version</TableHead>
            <TableHead>Environment</TableHead>
            <TableHead>Requested by</TableHead>
            <TableHead>Time</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {items.map((item) => (
            <TableRow key={item.id}>
              <TableCell>
                <DeploymentStatusBadge status={item.status} />
              </TableCell>
              <TableCell>
                <DeploymentLink item={item} />
                {item.operation_type === "rollback" ? (
                  <span className="ml-2 text-xs text-muted-foreground">rollback</span>
                ) : null}
              </TableCell>
              <TableCell>{environmentLabel(item.environment_type)}</TableCell>
              <TableCell>{item.requested_by_name ?? "Policy"}</TableCell>
              <TableCell>{formatDateTime(item.created_at)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function Pending({ items, total }: { items: DashboardSummary["pending"]; total: number }) {
  if (items.length === 0) return <Nothing>No requests are waiting for a decision.</Nothing>;
  return (
    <>
      <ul className="divide-y rounded-lg border">
        {items.map((item) => (
          <li key={item.deployment_id} className="flex flex-col gap-1 p-3 text-sm">
            <Link
              href={`/deployments/${item.deployment_id}`}
              className="font-medium underline underline-offset-4"
            >
              {item.application_name} {item.release_version} to{" "}
              {environmentLabel(item.environment_type)}
            </Link>
            <span className="text-muted-foreground">
              Requested by {item.requested_by_name ?? "Policy"} · {item.approvals} of{" "}
              {item.min_approvals} approvals · expires{" "}
              {formatDateTimeZone(item.approval_expires_at)}
            </span>
          </li>
        ))}
      </ul>
      <Shown shown={items.length} total={total} />
      <Link href="/approvals" className="text-sm underline underline-offset-4">
        All approvals
      </Link>
    </>
  );
}

function Failures({ items, total }: { items: Item[]; total: number }) {
  if (items.length === 0) return <Nothing>No failed or unhealthy deployments.</Nothing>;
  return (
    <>
      <ul className="divide-y rounded-lg border">
        {items.map((item) => (
          <li key={item.id} className="flex flex-col items-start gap-1 p-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <DeploymentStatusBadge status={item.status} />
              <DeploymentLink item={item} />
              <span>{environmentLabel(item.environment_type)}</span>
            </div>
            <span className="text-muted-foreground">
              {formatDateTime(item.created_at)}
              {item.error_summary ? ` · ${item.error_summary}` : null}
            </span>
            {item.workflow_url ? (
              <a
                href={item.workflow_url}
                target="_blank"
                rel="noreferrer"
                aria-label={`Workflow run of ${item.application_name} ${item.release_version}`}
                className="underline underline-offset-4"
              >
                Workflow run
              </a>
            ) : null}
          </li>
        ))}
      </ul>
      <Shown shown={items.length} total={total} />
    </>
  );
}

function DeadJobs({ jobs, total }: { jobs: DashboardSummary["dead_jobs"]; total: number }) {
  if (jobs.length === 0) return <Nothing>No dead jobs.</Nothing>;
  return (
    <>
      <p className="text-sm text-muted-foreground">
        Background jobs the worker gave up on after their last attempt.
      </p>
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Job</TableHead>
              <TableHead>Last error</TableHead>
              <TableHead>Attempts</TableHead>
              <TableHead>Last tried</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {jobs.map((job) => (
              <TableRow key={job.id}>
                <TableCell className="font-mono text-xs">{job.kind}</TableCell>
                <TableCell>{job.last_error ?? "—"}</TableCell>
                <TableCell>{job.attempts}</TableCell>
                <TableCell>{formatDateTime(job.updated_at)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <Shown shown={jobs.length} total={total} />
    </>
  );
}
