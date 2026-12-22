"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArrowLeft, CheckCircle2, ExternalLink } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";

import { connectStepIndex } from "@/components/applications/connect-steps";
import { useState } from "react";

import { ManualSteps } from "@/components/applications/connect-manual-steps";
import {
  isNotConnected,
  PickerActions,
  PickerNotice,
  RepositoryPicker,
  TruncationNote,
  useRepositoryList,
} from "@/components/applications/repository-picker";
import { environmentLabel } from "@/components/environments/environment-labels";
import { HealthTest } from "@/components/environments/health-test";
import { FormAlert } from "@/components/forms/form-input";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { PermissionDenied } from "@/components/states/permission-denied";
import { Button } from "@/components/ui/button";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import {
  type Application,
  applicationEnvironmentsQueryOptions,
  applicationQueryOptions,
  updateApplication,
} from "@/services/applications";
import { meQueryOptions } from "@/services/auth";
import {
  connectionQueryOptions,
  type DeployMethod,
  requestSetupPullRequest,
  type SetupPullRequest,
  setupPullRequestQueryOptions,
} from "@/services/connection";
import type { InstallationRepository } from "@/services/integrations";

const STEPS = ["GitHub", "Repository", "Environments", "Deploy method", "Setup pull request"];

const METHODS: { value: DeployMethod; label: string; text: string }[] = [
  {
    value: "ssh_compose",
    label: "SSH and Docker Compose",
    text: "Pulls the image by digest and restarts it over SSH.",
  },
  {
    value: "custom",
    label: "Custom",
    text: "The same guards, with one deploy step for you to replace.",
  },
];

const SETUP_MESSAGES: Record<string, string> = {
  github_not_connected: "GitHub isn't connected. Connect it in step 1, then try again.",
  repository_id_required: "Pick the repository in step 2 first.",
  repository_not_in_installation:
    "The GitHub App can't see this repository. Grant it access on GitHub, then try again.",
  application_archived: "This application is archived.",
  setup_not_renderable: "The setup files couldn't be generated for this application.",
  branch_refused:
    "The repository's default branch is named releaseguard/setup, which ReleaseGuard never writes to. Rename it, then try again.",
  github_refused: "GitHub refused the request. Check the App's access to the repository.",
  github_error: "GitHub kept failing. Try again in a few minutes.",
};

function setupMessage(code: string | null): string {
  return code && Object.hasOwn(SETUP_MESSAGES, code)
    ? SETUP_MESSAGES[code]
    : "The setup pull request couldn't be opened.";
}

function StepShell({
  index,
  current,
  done,
  onOpen,
  children,
}: {
  index: number;
  current: number;
  done: boolean;
  onOpen: () => void;
  children: React.ReactNode;
}) {
  const open = index === current;
  return (
    <li className="rounded-lg border">
      <button
        type="button"
        onClick={onOpen}
        aria-expanded={open}
        className="flex w-full items-center gap-2 px-4 py-3 text-left text-sm font-medium"
      >
        <span aria-hidden="true" className="text-muted-foreground">
          {index + 1}.
        </span>
        {STEPS[index]}
        {done ? (
          <span className="ml-auto inline-flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400">
            <CheckCircle2 aria-hidden="true" className="size-4" />
            Done
          </span>
        ) : null}
      </button>
      {open ? <div className="flex flex-col gap-3 border-t px-4 py-3">{children}</div> : null}
    </li>
  );
}

function GithubStep({ done, isAdmin }: { done: boolean; isAdmin: boolean }) {
  if (done) return <p className="text-sm">GitHub is connected.</p>;
  return (
    <p className="text-sm">
      GitHub isn&apos;t connected yet.{" "}
      {isAdmin ? (
        <Link href="/settings/github" className="underline underline-offset-4">
          Connect GitHub in Settings
        </Link>
      ) : (
        "Ask an Admin to connect GitHub"
      )}
    </p>
  );
}

function repositoryError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "github_not_connected") {
      return "GitHub isn't connected. Connect it in step 1, then try again.";
    }
    if (error.code === "repository_mismatch")
      return "The repository doesn't match what GitHub reports.";
    if (error.status === 409 || error.status === 422) return error.message;
  }
  return "The repository couldn't be saved.";
}

function RepositoryStep({ app, active }: { app: Application; active: boolean }) {
  const queryClient = useQueryClient();
  const linked = app.repository_id !== null;
  const list = useRepositoryList(active && !linked);
  const [selected, setSelected] = useState<InstallationRepository | null>(null);
  const save = useMutation({
    mutationFn: (repo: InstallationRepository) =>
      updateApplication(app.id, {
        repository_owner: repo.owner,
        repository_name: repo.name,
        repository_id: repo.github_repository_id,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(applicationQueryOptions(app.id).queryKey, updated);
      void queryClient.invalidateQueries({ queryKey: connectionQueryOptions(app.id).queryKey });
    },
  });
  if (linked) {
    return (
      <p className="text-sm">
        Linked to{" "}
        <span className="font-mono text-xs">
          {app.repository_owner}/{app.repository_name}
        </span>
        .
      </p>
    );
  }
  const items = list.query.data?.items ?? [];
  return (
    <>
      {list.query.isPending ? <LoadingState label="Loading repositories…" /> : null}
      <PickerNotice list={list} />
      {items.length > 0 ? (
        <>
          <RepositoryPicker
            items={items}
            selectedId={selected?.github_repository_id ?? null}
            onSelect={setSelected}
          />
          <TruncationNote listing={list.query.data} />
        </>
      ) : null}
      {isNotConnected(list) ? null : <PickerActions list={list} />}
      {save.isError ? <FormAlert>{repositoryError(save.error)}</FormAlert> : null}
      <div>
        <Button
          type="button"
          disabled={selected === null || save.isPending}
          onClick={() => selected && save.mutate(selected)}
        >
          {save.isPending ? "Saving…" : "Use this repository"}
        </Button>
      </div>
    </>
  );
}

function SetupStep({
  app,
  method,
  onMethod,
}: {
  app: Application;
  method: DeployMethod;
  onMethod: (method: DeployMethod) => void;
}) {
  const queryClient = useQueryClient();
  const setup = useQuery(setupPullRequestQueryOptions(app.id));
  const environments = useQuery(applicationEnvironmentsQueryOptions(app.id));
  const request = useMutation({
    mutationFn: () => requestSetupPullRequest(app.id, { deploy_method: method }),
    onSuccess: (row: SetupPullRequest) =>
      queryClient.setQueryData(setupPullRequestQueryOptions(app.id).queryKey, row),
  });
  const row = setup.data;
  const requestError = request.error instanceof ApiError ? request.error : null;
  return (
    <>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Deploy method</legend>
        {METHODS.map((m) => (
          <label key={m.value} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="deploy_method"
              value={m.value}
              checked={method === m.value}
              onChange={() => onMethod(m.value)}
              className="mt-1"
            />
            <span>
              <span className="font-medium">{m.label}</span>
              <br />
              <span className="text-muted-foreground">{m.text}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {setup.isError && row === undefined ? (
        <ApiErrorState error={setup.error} onRetry={() => void setup.refetch()} />
      ) : null}
      {row?.status === "opened" ? (
        <p className="text-sm">
          Pull request opened:{" "}
          {row.pr_url ? (
            <a
              href={row.pr_url}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 underline underline-offset-4"
            >
              #{row.pr_number}
              <ExternalLink aria-hidden="true" className="size-3" />
              <span className="sr-only">(opens GitHub in a new tab)</span>
            </a>
          ) : (
            `#${row.pr_number}`
          )}
          . Merge it on GitHub, then finish the manual steps below.
        </p>
      ) : null}
      {row?.status === "requested" ? (
        <p role="status" className="text-sm text-muted-foreground">
          Opening the pull request…
        </p>
      ) : null}
      {row?.status === "needs_permission" ? (
        <div
          role="alert"
          className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm"
        >
          The GitHub App needs a permission to open the pull request.{" "}
          {row.permission_url ? (
            <a
              href={row.permission_url}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 underline underline-offset-4"
            >
              Accept the new permissions on GitHub
              <ExternalLink aria-hidden="true" className="size-3" />
              <span className="sr-only">(opens GitHub in a new tab)</span>
            </a>
          ) : (
            "Ask an Admin to accept the new permissions on GitHub."
          )}{" "}
          Then request again.
        </div>
      ) : null}
      {row?.status === "failed" ? <FormAlert>{setupMessage(row.error_code)}</FormAlert> : null}
      {requestError ? <FormAlert>{setupMessage(requestError.code)}</FormAlert> : null}
      {request.isError && !requestError ? (
        <FormAlert>The request couldn&apos;t be sent. Try again.</FormAlert>
      ) : null}
      <div>
        <Button
          type="button"
          disabled={request.isPending || row?.status === "requested"}
          onClick={() => request.mutate()}
        >
          {row?.status === "needs_permission" || row?.status === "failed"
            ? "Request again"
            : "Open setup pull request"}
        </Button>
      </div>
      <ManualSteps application={app} deployMethod={method} environments={environments.data ?? []} />
    </>
  );
}

/** The Connect repository wizard: GitHub, repository, environments, deploy method, setup PR. */
export function ConnectWizard() {
  const { applicationId } = useParams<{ applicationId: string }>();
  const { data: me } = useQuery(meQueryOptions);
  const allowed = can(me?.role, "manage_applications");
  const isAdmin = can(me?.role, "manage_github_integration");
  const application = useQuery({ ...applicationQueryOptions(applicationId), enabled: allowed });
  const connection = useQuery({ ...connectionQueryOptions(applicationId), enabled: allowed });
  const environments = useQuery({
    ...applicationEnvironmentsQueryOptions(applicationId),
    enabled: allowed,
  });
  const searchParams = useSearchParams();
  const [current, setCurrent] = useState(() => connectStepIndex(searchParams.get("step")));
  const [method, setMethod] = useState<DeployMethod>("ssh_compose");

  const back = (
    <div>
      <Button asChild variant="ghost" size="sm" className="-ml-2">
        <Link href={`/applications/${applicationId}`}>
          <ArrowLeft aria-hidden="true" />
          {application.data?.name ?? "Application"}
        </Link>
      </Button>
    </div>
  );

  if (!me) return <LoadingState label="Loading…" />;
  if (!allowed) {
    return (
      <>
        {back}
        <PermissionDenied what="connect a repository" />
      </>
    );
  }
  if (application.isPending) return <LoadingState label="Loading application…" />;
  if (application.data === undefined) {
    return <ApiErrorState error={application.error} onRetry={() => void application.refetch()} />;
  }
  const app = application.data;
  if (app.status === "archived") {
    return (
      <>
        {back}
        <EmptyState
          icon={Archive}
          title="This application is archived"
          description="An archived application can't be connected to a repository."
        />
      </>
    );
  }
  const githubDone =
    connection.data?.items.find((item) => item.key === "github_app")?.status === "done";
  const open = (index: number) => () => setCurrent(index);

  return (
    <>
      {back}
      <section className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Connect repository</h1>
        <p className="text-sm text-muted-foreground">
          Link {app.name} to its GitHub repository and open the pull request that adds the deploy
          workflow.
        </p>
      </section>
      <ol className="flex flex-col gap-3">
        <StepShell index={0} current={current} done={githubDone} onOpen={open(0)}>
          {connection.isPending ? (
            <LoadingState label="Checking GitHub…" />
          ) : connection.data === undefined ? (
            <ApiErrorState error={connection.error} onRetry={() => void connection.refetch()} />
          ) : (
            <GithubStep done={githubDone} isAdmin={isAdmin} />
          )}
        </StepShell>
        <StepShell index={1} current={current} done={app.repository_id !== null} onOpen={open(1)}>
          <RepositoryStep app={app} active={current === 1} />
        </StepShell>
        <StepShell index={2} current={current} done={false} onOpen={open(2)}>
          {environments.isPending ? <LoadingState label="Loading environments…" /> : null}
          {environments.isError && environments.data === undefined ? (
            <ApiErrorState error={environments.error} onRetry={() => void environments.refetch()} />
          ) : null}
          {environments.data ? (
            <ul className="flex flex-col gap-2 text-sm">
              {environments.data.map((env) => (
                <li key={env.id} className="flex flex-col gap-2">
                  <div className="flex items-center gap-3">
                    <span className="font-medium">{environmentLabel(env.environment_type)}</span>
                    {isAdmin ? (
                      <Link
                        href={`/applications/${app.id}/environments/${env.id}`}
                        aria-label={`Configure ${environmentLabel(env.environment_type)}`}
                        className="text-xs underline underline-offset-4"
                      >
                        Configure
                      </Link>
                    ) : null}
                  </div>
                  {isAdmin && env.health_url ? (
                    <HealthTest environmentId={env.id} disabled={false} />
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
          <p className="text-sm text-muted-foreground">
            On GitHub, create environments with the same names, set the deployment branch policy to
            the default branch only, and add no required reviewers (ReleaseGuard approves). Set each
            health URL in Configure, then Test it here: a test never changes the environment&apos;s
            health.
          </p>
        </StepShell>
        <StepShell index={3} current={current} done={false} onOpen={open(3)}>
          <p className="text-sm text-muted-foreground">
            Choose it in the next step, next to the button that opens the pull request. The default
            is SSH and Docker Compose.
          </p>
          <div>
            <Button type="button" variant="outline" size="sm" onClick={open(4)}>
              Continue
            </Button>
          </div>
        </StepShell>
        <StepShell
          index={4}
          current={current}
          done={
            connection.data?.items.some(
              (item) => item.key === "setup_pull_request" && item.status === "done",
            ) ?? false
          }
          onOpen={open(4)}
        >
          <SetupStep app={app} method={method} onMethod={setMethod} />
        </StepShell>
      </ol>
    </>
  );
}
