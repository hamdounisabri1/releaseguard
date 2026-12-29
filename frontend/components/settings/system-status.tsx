"use client";

import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, MinusCircle, XCircle } from "lucide-react";
import Link from "next/link";
import { useSyncExternalStore } from "react";

import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { PermissionDenied } from "@/components/states/permission-denied";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import { meQueryOptions } from "@/services/auth";
import { type SystemStatus, systemStatusQueryOptions } from "@/services/system";

type Level = "ok" | "bad" | "neutral";

type Item = {
  key: string;
  title: string;
  level: Level;
  /** Plain words next to the icon, so the state never rests on color. */
  text: string;
  detail?: string;
  /** What to do when the item is red. */
  fix?: React.ReactNode;
};

const noSubscription = () => () => {};

/** The page's hostname, read after mount ("" while rendering on the server). */
function useHostname(): string {
  return useSyncExternalStore(
    noSubscription,
    () => window.location.hostname,
    () => "",
  );
}

export function isLocalHost(hostname: string): boolean {
  return hostname === "localhost" || hostname === "127.0.0.1" || hostname === "[::1]";
}

function Cmd({ children }: { children: string }) {
  return (
    <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs break-all">{children}</code>
  );
}

export function buildItems(status: SystemStatus, hostname: string): Item[] {
  const { worker, migrations, github_app: app, webhooks, ai } = status;
  const items: Item[] = [];

  items.push(
    worker.status === "up"
      ? {
          key: "worker",
          title: "Worker",
          level: "ok",
          text: "Running",
          detail: worker.last_seen_at
            ? `Last seen ${formatDateTime(worker.last_seen_at)}`
            : undefined,
        }
      : {
          key: "worker",
          title: "Worker",
          level: "bad",
          text: "Not running",
          detail: worker.last_seen_at
            ? `Last seen ${formatDateTime(worker.last_seen_at)}`
            : "The worker has never reported.",
          fix: (
            <>
              Start it with <Cmd>{worker.start_command}</Cmd>
              {worker.dev_start_command ? (
                <>
                  , or from a source checkout with <Cmd>{worker.dev_start_command}</Cmd>
                </>
              ) : null}
              . Deployments wait until it runs.
            </>
          ),
        },
  );

  items.push(
    migrations.at_head
      ? {
          key: "migrations",
          title: "Database migrations",
          level: "ok",
          text: "Up to date",
          detail: migrations.current ? `Revision ${migrations.current}` : undefined,
        }
      : {
          key: "migrations",
          title: "Database migrations",
          level: "bad",
          text: "Behind",
          detail: `Database at ${migrations.current ?? "no revision"}, this build expects ${migrations.head ?? "unknown"}.`,
          fix: (
            <>
              Run{" "}
              <Cmd>
                docker compose --env-file .env -f infra/docker-compose.prod.yml run --rm migrate
              </Cmd>
              {worker.dev_start_command ? (
                <>
                  , or from a source checkout <Cmd>uv run alembic upgrade head</Cmd>
                </>
              ) : null}
              .
            </>
          ),
        },
  );

  if (!app.configured) {
    items.push({
      key: "github_app",
      title: "GitHub App",
      level: "bad",
      text: "Not configured",
      fix: (
        <>
          Create or add the App on the{" "}
          <Link className="underline" href="/setup">
            GitHub App setup page
          </Link>
          .
        </>
      ),
    });
  } else if (app.reachability === "unreachable") {
    items.push({
      key: "github_app",
      title: "GitHub App",
      level: "bad",
      text: "GitHub unreachable",
      detail: app.checked_at ? `Checked ${formatDateTime(app.checked_at)}` : undefined,
      fix: "Check the App's credentials (id and private key) and that this server can make outbound HTTPS calls to api.github.com.",
    });
  } else if (app.reachability === "reachable") {
    items.push({
      key: "github_app",
      title: "GitHub App",
      level: "ok",
      text: "Configured and reachable",
      detail: app.checked_at ? `Checked ${formatDateTime(app.checked_at)}` : undefined,
    });
  } else {
    items.push({
      key: "github_app",
      title: "GitHub App",
      level: "neutral",
      text: "Configured, not checked yet",
      detail: "The worker checks GitHub every few minutes.",
    });
  }

  if (webhooks.last_delivery_at) {
    items.push({
      key: "webhooks",
      title: "Webhooks",
      level: "ok",
      text: "Receiving deliveries",
      detail: `Last delivery ${formatDateTime(webhooks.last_delivery_at)}`,
    });
  } else if (isLocalHost(hostname)) {
    items.push({
      key: "webhooks",
      title: "Webhooks",
      level: "neutral",
      text: "No delivery yet",
      detail:
        "This instance runs on localhost, which GitHub can't reach, so no webhook arrives. That's expected: the reconcile sweep keeps deployment status moving.",
    });
  } else {
    items.push({
      key: "webhooks",
      title: "Webhooks",
      level: "bad",
      text: "No delivery yet",
      fix: (
        <>
          Check that the App&apos;s webhook URL is{" "}
          <Cmd>{`https://${hostname || "<your host>"}/api/v1/github/webhooks`}</Cmd> and look at its
          Recent Deliveries on GitHub.
        </>
      ),
    });
  }

  items.push({
    key: "ai",
    title: "AI assistant",
    level: "neutral",
    text: ai.enabled ? "On" : "Off",
    detail: ai.enabled ? undefined : "Optional. Deployments never depend on it.",
  });

  return items;
}

const ICON = {
  ok: { Icon: CheckCircle2, className: "text-emerald-600 dark:text-emerald-400" },
  bad: { Icon: XCircle, className: "text-red-600 dark:text-red-400" },
  neutral: { Icon: MinusCircle, className: "text-muted-foreground" },
} as const;

function StatusCard({ item }: { item: Item }) {
  const { Icon, className } = ICON[item.level];
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Icon aria-hidden="true" className={`size-5 ${className}`} />
          {item.title}
          <span className="text-sm font-normal">{item.text}</span>
        </CardTitle>
      </CardHeader>
      {item.detail || item.fix ? (
        <CardContent className="flex flex-col gap-2 text-sm">
          {item.detail ? <p className="text-muted-foreground">{item.detail}</p> : null}
          {item.fix ? (
            <p role="alert">
              <span className="font-medium">What to do: </span>
              {item.fix}
            </p>
          ) : null}
        </CardContent>
      ) : null}
    </Card>
  );
}

/** Settings → System: worker, migrations, GitHub App, webhooks and AI (Admin). */
export function SystemStatusSettings() {
  const meQuery = useQuery(meQueryOptions);
  const me = meQuery.data;
  const allowed = can(me?.role, "manage_workspace");
  const status = useQuery({ ...systemStatusQueryOptions(), enabled: allowed });
  const hostname = useHostname();

  const heading = (
    <section className="flex flex-col gap-1">
      <h1 className="text-2xl font-semibold tracking-tight">System status</h1>
      <p className="text-sm text-muted-foreground">
        Whether the parts ReleaseGuard depends on are running. Refreshes every 15 seconds.
      </p>
    </section>
  );

  let body: React.ReactNode;
  if ((me && !allowed) || (status.error instanceof ApiError && status.error.status === 403)) {
    body = <PermissionDenied what="see the system status" />;
  } else if (me === undefined && meQuery.error) {
    // No role yet means the status query never runs: show the failure, not an endless spinner.
    body = <ApiErrorState error={meQuery.error} onRetry={() => void meQuery.refetch()} />;
  } else if (status.data === undefined && status.error) {
    body = <ApiErrorState error={status.error} onRetry={() => void status.refetch()} />;
  } else if (status.data === undefined) {
    body = <LoadingState label="Loading system status…" />;
  } else {
    body = (
      <div className="grid gap-4 md:grid-cols-2">
        {buildItems(status.data, hostname).map((item) => (
          <StatusCard key={item.key} item={item} />
        ))}
      </div>
    );
  }

  return (
    <>
      {heading}
      {body}
    </>
  );
}
