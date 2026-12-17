"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ExternalLink } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { RequestDeploymentDialog } from "@/components/deployments/request-deployment-dialog";
import { DeploymentsTable } from "@/components/deployments/deployments-table";
import { ReleaseNotesPanel } from "@/components/releases/release-notes-panel";
import { ReleaseSourceBadge } from "@/components/releases/release-source-badge";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { isUuid } from "@/lib/ids";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import { meQueryOptions } from "@/services/auth";
import { type Release, releaseQueryOptions } from "@/services/releases";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm break-all">{children}</dd>
    </div>
  );
}

function ExternalAnchor({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
    >
      {children}
      <ExternalLink aria-hidden="true" className="size-3" />
      <span className="sr-only">(opens GitHub in a new tab)</span>
    </a>
  );
}

function BuildCard({ release }: { release: Release }) {
  const image = `${release.image_repository}@${release.image_digest}`;
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Build</h2>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid gap-3 sm:grid-cols-2">
          <Field label="Image digest">
            <span className="font-mono text-xs">{release.image_digest}</span>
          </Field>
          <Field label="Image">
            <span className="font-mono text-xs">{image}</span>
          </Field>
          <Field label="Tag">
            {release.image_tag ? (
              <span className="font-mono text-xs">{release.image_tag}</span>
            ) : (
              <span className="text-muted-foreground">None (deploys use the digest)</span>
            )}
          </Field>
          <Field label="Commit">
            <span className="font-mono text-xs">{release.commit_sha}</span>
          </Field>
          <Field label="Branch">
            {release.branch ?? <span className="text-muted-foreground">Not recorded</span>}
          </Field>
          <Field label="Workflow run">
            {release.workflow_url ? (
              <ExternalAnchor href={release.workflow_url}>
                Run {release.workflow_run_id}
              </ExternalAnchor>
            ) : (
              <span className="text-muted-foreground">Registered by hand</span>
            )}
          </Field>
        </dl>
      </CardContent>
    </Card>
  );
}

/** The request button, for roles that may request (the API still answers 403 otherwise). */
function RequestAction({ release }: { release: Release }) {
  const { data: me } = useQuery(meQueryOptions);
  if (!me || !can(me.role, "request_deployments")) return null;
  return <RequestDeploymentDialog release={release} />;
}

const NOT_FOUND = new ApiError(404, "not_found", "This release doesn't exist.");

/** One release: version, commit, digest, source, the CI run that built it and its deployments. */
export function ReleaseDetails() {
  const { releaseId } = useParams<{ releaseId: string }>();
  const valid = isUuid(releaseId);
  const query = useQuery({ ...releaseQueryOptions(releaseId), enabled: valid });

  if (!valid) return <ApiErrorState error={NOT_FOUND} />;

  if (query.isPending) return <LoadingState label="Loading release…" />;
  // A failed background refetch keeps the loaded page on screen; another workspace's release is
  // a 404 from the API, shown as "Not found" (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }

  const release = query.data;
  return (
    <>
      <div>
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link href={`/applications/${release.application_id}`}>
            <ArrowLeft aria-hidden="true" />
            Application
          </Link>
        </Button>
      </div>
      <section className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight">
            <span className="break-words">Release {release.version}</span>
            <ReleaseSourceBadge source={release.source} />
          </h1>
          <p className="text-sm text-muted-foreground">
            Registered{" "}
            <time dateTime={release.created_at}>{formatDateTime(release.created_at)}</time>
          </p>
        </div>
        <RequestAction release={release} />
      </section>
      <BuildCard release={release} />
      {release.release_notes ? (
        <Card>
          <CardHeader>
            <CardTitle>
              <h2>Release notes</h2>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-sm whitespace-pre-wrap">{release.release_notes}</p>
          </CardContent>
        </Card>
      ) : null}
      <ReleaseNotesPanel releaseId={release.id} />
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold">Deployments</h2>
        <DeploymentsTable
          filters={{ releaseId: release.id }}
          emptyDescription="This release hasn't been deployed to any environment yet."
        />
      </section>
    </>
  );
}
