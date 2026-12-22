"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Loader2, PlugZap, Unplug } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { TruncationNote } from "@/components/applications/repository-picker";
import { FormAlert } from "@/components/forms/form-input";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { PermissionDenied } from "@/components/states/permission-denied";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import { meQueryOptions } from "@/services/auth";
import {
  connectGitHub,
  currentIntegration,
  disconnectIntegration,
  INSTALL_URL_MAX_CHECKS,
  type Integration,
  integrationsQueryKey,
  integrationsQueryOptions,
  installUrlQueryOptions,
  parseCallbackParams,
  repositoriesQueryOptions,
  startGitHubInstall,
} from "@/services/integrations";
import { systemStatusQueryOptions } from "@/services/system";

export const SETTINGS_GITHUB_PATH = "/settings/github";

const STATUS: Record<Integration["status"], { label: string; className: string }> = {
  pending: {
    label: "Checking with GitHub",
    className: "border-transparent bg-blue-600 text-white dark:bg-blue-500",
  },
  active: {
    label: "Connected",
    className:
      "border-transparent bg-emerald-600 text-white dark:bg-emerald-500 dark:text-emerald-950",
  },
  invalid: {
    label: "Couldn't be verified",
    className: "border-transparent bg-red-600 text-white dark:bg-red-500",
  },
  disconnected: {
    label: "Disconnected",
    className: "border-transparent bg-muted text-muted-foreground",
  },
};

function failureMessage(error: unknown, action: "connect" | "disconnect"): string {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.code === "invalid_install_state") {
    return "This GitHub link expired, was already used or didn't start on this page, so nothing was linked. Connect again.";
  }
  if (error.status === 403) {
    return `Your role in this workspace doesn't allow you to ${action} the GitHub App.`;
  }
  if (error.status === 409 || error.status === 404) return error.message;
  return `The GitHub App couldn't be ${action}ed. Try again in a moment.`;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm break-all">{children}</dd>
    </div>
  );
}

/**
 * "Connect GitHub": gets an install link whose `state` the backend bound to this session, then
 * opens it. Without a slug, how to install it by hand.
 */
function ConnectButton({ label }: { label: string }) {
  const installUrl = useQuery(installUrlQueryOptions());
  // Without a link: is there no App at all, or an env App whose GITHUB_APP_SLUG is missing?
  // (The install-url answer is null in both cases; a stored App always has its slug.)
  const systemStatus = useQuery({
    ...systemStatusQueryOptions(),
    enabled: installUrl.data === null,
    refetchInterval: false,
  });
  const queryClient = useQueryClient();
  const start = useMutation({
    mutationFn: startGitHubInstall,
    onSuccess: (url) => window.location.assign(url),
  });
  const { reset } = start;
  // Back from GitHub restores this page from the back-forward cache with the button still
  // disabled (it stays disabled after success so a double click can't replace the state).
  useEffect(() => {
    const onShow = (event: PageTransitionEvent) => {
      if (event.persisted) reset();
    };
    window.addEventListener("pageshow", onShow);
    return () => window.removeEventListener("pageshow", onShow);
  }, [reset]);
  if (installUrl.isPending) return null;
  if (installUrl.isError) {
    return (
      <div className="flex flex-col items-start gap-2">
        <FormAlert>The GitHub install link couldn&apos;t be loaded.</FormAlert>
        <Button variant="outline" size="sm" onClick={() => void installUrl.refetch()}>
          Try again
        </Button>
      </div>
    );
  }
  const url = installUrl.data;
  if (!url && systemStatus.data?.github_app.source === "env") {
    return (
      <div className="flex flex-col items-start gap-2 text-sm text-muted-foreground">
        <p>
          A GitHub App is set in the env file, but without{" "}
          <code className="font-mono">GITHUB_APP_SLUG</code>, so its install link can&apos;t be
          built. Add the App&apos;s slug (the last part of its github.com/apps/… address) to the env
          file, then recreate the backend and worker.
        </p>
      </div>
    );
  }
  if (!url) {
    // Still asking: an App created on /setup a moment ago reaches the API within 15 s.
    // Reading `dataUpdatedAt` subscribes this component to every answer (TanStack Query re-renders
    // only for result fields that are read; `data` stays null), so "Checking…" ends with the polling.
    const answers = installUrl.dataUpdatedAt
      ? (queryClient.getQueryState(installUrlQueryOptions().queryKey)?.dataUpdateCount ?? 0)
      : 0;
    const checking = answers < INSTALL_URL_MAX_CHECKS;
    return (
      <div className="flex flex-col items-start gap-2 text-sm text-muted-foreground">
        <p>
          No GitHub App yet. Create one from ReleaseGuard: GitHub fills in its name, permissions and
          webhook, and no keys are copied by hand.
        </p>
        <Button asChild variant="outline" size="sm">
          <Link href="/setup">Create GitHub App</Link>
        </Button>
        {checking ? (
          <p role="status" className="flex items-center gap-2">
            <Loader2 aria-hidden="true" className="size-4 animate-spin" />
            Checking for an App created a moment ago…
          </p>
        ) : null}
        <p className="text-xs">
          Already have an App? Set <code className="font-mono">GITHUB_APP_SLUG</code> and its other
          settings in the env file instead.
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col items-start gap-2">
      <Button disabled={start.isPending || start.isSuccess} onClick={() => start.mutate()}>
        {start.isPending ? (
          <Loader2 aria-hidden="true" className="animate-spin" />
        ) : (
          <PlugZap aria-hidden="true" />
        )}
        {label}
      </Button>
      {start.isError ? <FormAlert>{failureMessage(start.error, "connect")}</FormAlert> : null}
    </div>
  );
}

function DisconnectButton({ integration }: { integration: Integration }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const disconnect = useMutation({
    mutationFn: () => disconnectIntegration(integration.id),
    onSuccess: async () => {
      setOpen(false);
      await queryClient.invalidateQueries({ queryKey: integrationsQueryKey });
    },
  });
  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) disconnect.reset();
      }}
    >
      <AlertDialogTrigger asChild>
        <Button variant="outline">
          <Unplug aria-hidden="true" />
          Disconnect
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Disconnect GitHub?</AlertDialogTitle>
          <AlertDialogDescription>
            ReleaseGuard stops dispatching deploy workflows at once. Releases, deployments and the
            audit log stay. Uninstall the App on GitHub as well if you no longer need it.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {disconnect.isError ? (
          <FormAlert>{failureMessage(disconnect.error, "disconnect")}</FormAlert>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={disconnect.isPending}>Cancel</AlertDialogCancel>
          {/* A plain button, not AlertDialogAction: that one closes the dialog before the request ends. */}
          <Button
            variant="destructive"
            disabled={disconnect.isPending}
            onClick={() => disconnect.mutate()}
          >
            {disconnect.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
            Disconnect
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/** The repositories the installation can access, as last synced; linked ones open their application. */
function ConnectedRepositories() {
  const repositories = useQuery(repositoriesQueryOptions());
  if (repositories.isPending) return <span className="text-muted-foreground">Loading…</span>;
  if (repositories.data === undefined) {
    return (
      <span className="flex flex-wrap items-center gap-2">
        <span className="text-destructive">The repository list couldn&apos;t be loaded.</span>
        <Button variant="outline" size="sm" onClick={() => void repositories.refetch()}>
          Try again
        </Button>
      </span>
    );
  }
  if (repositories.data.items.length === 0) {
    return (
      <span className="text-muted-foreground">
        No repositories granted: add them on GitHub, then refresh the list in New application.
      </span>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <ul className="flex flex-col gap-1">
        {repositories.data.items.map((repo) => (
          <li key={repo.github_repository_id} className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs">{repo.full_name}</span>
            {repo.private ? <Badge variant="outline">Private</Badge> : null}
            {repo.archived ? <Badge variant="outline">Archived</Badge> : null}
            {repo.application_id ? (
              <Link
                href={`/applications/${repo.application_id}`}
                className="text-xs underline-offset-4 hover:underline"
              >
                Linked application
              </Link>
            ) : (
              <span className="text-xs text-muted-foreground">Not linked</span>
            )}
          </li>
        ))}
      </ul>
      <TruncationNote listing={repositories.data} />
    </div>
  );
}

function IntegrationCard({ integration }: { integration: Integration | undefined }) {
  const status =
    integration && Object.hasOwn(STATUS, integration.status)
      ? STATUS[integration.status]
      : undefined;
  const linked = integration !== undefined && integration.status !== "disconnected";
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2 className="flex flex-wrap items-center gap-2">
            GitHub App
            {!linked ? (
              <Badge variant="outline">Not connected</Badge>
            ) : status ? (
              <Badge className={status.className}>
                <span className="sr-only">Installation status: </span>
                {status.label}
              </Badge>
            ) : (
              <Badge variant="outline" className="text-muted-foreground">
                Unknown status
              </Badge>
            )}
          </h2>
        </CardTitle>
        {linked ? (
          <CardAction>
            <DisconnectButton integration={integration} />
          </CardAction>
        ) : null}
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {linked ? (
          <>
            {integration.status === "invalid" ? (
              <FormAlert>
                GitHub didn&apos;t confirm that the account you connected with can access this
                installation (or the check expired). Disconnect it, then connect again.
              </FormAlert>
            ) : null}
            <dl className="grid gap-3 sm:grid-cols-2">
              <Field label="Account">
                {integration.account_login ? (
                  <a
                    href={`https://github.com/${integration.account_login}`}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  >
                    {integration.account_login}
                    <ExternalLink aria-hidden="true" className="size-3" />
                    <span className="sr-only">(opens GitHub in a new tab)</span>
                  </a>
                ) : (
                  <span className="text-muted-foreground">Not confirmed yet</span>
                )}
              </Field>
              <Field label="Installation id">
                <span className="font-mono text-xs">{integration.installation_id}</span>
              </Field>
              <Field label="Connected">
                {integration.connected_at ? (
                  <time dateTime={integration.connected_at}>
                    {formatDateTime(integration.connected_at)}
                  </time>
                ) : (
                  <span className="text-muted-foreground">Not yet</span>
                )}
              </Field>
              <Field label="Repositories">
                {integration.status === "active" ? (
                  <ConnectedRepositories />
                ) : (
                  <span className="text-muted-foreground">
                    {status ? "Known once GitHub confirms the install" : "Unknown"}
                  </span>
                )}
              </Field>
            </dl>
          </>
        ) : (
          <>
            <p className="text-sm text-muted-foreground">
              Connect the GitHub App so ReleaseGuard can start your deploy workflows and follow
              their runs. It asks for Actions (read and write), Metadata (read), and Contents, Pull
              requests and Workflows (read and write), which only the setup pull request uses.
            </p>
            <div>
              <ConnectButton label="Connect GitHub" />
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * Handles GitHub's redirect after an install (`?code=…&installation_id=…&setup_action=…&state=…`).
 * The id is untrusted (anyone can craft the link): the page posts it only with GitHub's OAuth
 * `code` and the `state`, which the backend accepts only from this session's own Connect, once.
 * A link without them is never posted. The worker then checks with GitHub that the Admin can
 * access the installation.
 */
function useSetupCallback(enabled: boolean) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();
  const handled = useRef(false);
  const callback = parseCallbackParams(searchParams);
  const connect = useMutation({
    mutationFn: connectGitHub,
    onSettled: () => queryClient.invalidateQueries({ queryKey: integrationsQueryKey }),
  });
  const { mutate } = connect;
  const body = callback.kind === "ready" ? callback.body : null;
  const update = callback.kind === "update";

  useEffect(() => {
    if (!enabled || handled.current) return;
    if (update) {
      // GitHub's redirect after a change made there: nothing to link.
      handled.current = true;
      router.replace(SETTINGS_GITHUB_PATH);
      return;
    }
    if (body === null) return;
    handled.current = true;
    mutate(body);
    // Drops the code and state from the address bar (and the browser history).
    router.replace(SETTINGS_GITHUB_PATH);
  }, [enabled, body, update, mutate, router]);

  return {
    connect,
    problem:
      callback.kind === "malformed" || callback.kind === "unverifiable" ? callback.kind : null,
  };
}

/** Settings → GitHub: the App installation's status, its account and repositories (Admin). */
export function GitHubIntegrationSettings() {
  const { data: me } = useQuery(meQueryOptions);
  const allowed = can(me?.role, "manage_github_integration");
  const integrations = useQuery({ ...integrationsQueryOptions(), enabled: allowed });
  const { connect, problem } = useSetupCallback(allowed);

  const heading = (
    <section className="flex flex-col gap-1">
      <h1 className="text-2xl font-semibold tracking-tight">GitHub</h1>
      <p className="text-sm text-muted-foreground">
        The GitHub App lets ReleaseGuard dispatch deploy workflows and receive their results.
      </p>
    </section>
  );

  if (me && !allowed) {
    return (
      <>
        {heading}
        <PermissionDenied what="manage the GitHub integration" />
      </>
    );
  }
  if (!me || integrations.isPending) return <LoadingState label="Loading GitHub integration…" />;
  if (integrations.data === undefined) {
    return <ApiErrorState error={integrations.error} onRetry={() => void integrations.refetch()} />;
  }

  const current = currentIntegration(integrations.data);
  return (
    <>
      {heading}
      {connect.isError ? <FormAlert>{failureMessage(connect.error, "connect")}</FormAlert> : null}
      {problem === "malformed" ? (
        <FormAlert>
          GitHub sent back an installation link that isn&apos;t valid. Try again.
        </FormAlert>
      ) : null}
      {problem === "unverifiable" ? (
        <FormAlert>
          This installation link didn&apos;t come from a Connect started here, so nothing was
          linked. To link an installation, use Connect GitHub.
        </FormAlert>
      ) : null}
      {connect.isPending ? <LoadingState label="Linking the installation…" rows={1} /> : null}
      <IntegrationCard integration={current} />
    </>
  );
}
