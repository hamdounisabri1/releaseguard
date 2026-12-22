"use client";

import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Circle, ExternalLink, XCircle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { connectStepHref, type ConnectStep } from "@/components/applications/connect-steps";
import { environmentLabel } from "@/components/environments/environment-labels";
import { HealthTest } from "@/components/environments/health-test";
import { Button } from "@/components/ui/button";
import { labelFor } from "@/lib/labels";
import { can, type Capability } from "@/lib/permissions";
import { meQueryOptions } from "@/services/auth";
import { applicationEnvironmentsQueryOptions } from "@/services/applications";
import { type ConnectionItem, type ConnectionItemKey, guideHref } from "@/services/connection";

export const LABELS: Record<ConnectionItemKey, string> = {
  github_app: "GitHub App connected",
  repository_listed: "Repository visible to the App",
  repository_id: "Repository linked",
  setup_pull_request: "Setup pull request merged",
  first_release: "First release registered",
  first_deployment: "First deployment",
  health_url: "Health URL tested",
};

const STATUS_TEXT = { done: "Done", pending: "To do", failed: "Failed" } as const;

const HOW_TO: Record<ConnectionItemKey, string[]> = {
  github_app: [
    "Open Settings, GitHub, and choose Connect.",
    "Install the ReleaseGuard App on your account or organization.",
    "Come back here: the link finishes by itself.",
  ],
  repository_listed: [
    "Open the GitHub App's settings and add this repository to the installation.",
    "Check it again here.",
  ],
  repository_id: [
    "Open Connect repository and pick the repository in step 2.",
    "Save the choice, then check it again here.",
  ],
  setup_pull_request: [
    "Request the setup pull request in Connect repository (step 5).",
    "Review and merge the pull request on GitHub.",
    "GitHub is re-read every 5 minutes.",
  ],
  first_release: [
    "Merge the setup pull request so the CI workflow can register releases.",
    "Push a commit to the default branch and let CI finish.",
  ],
  first_deployment: [
    "Open the Releases tab and pick a release.",
    "Request a deployment to Development.",
  ],
  health_url: [
    "Set the environment's health URL in its settings.",
    "Press Test to call it from ReleaseGuard.",
  ],
};

/** Where a "Do it" goes, and what it needs. */
type DoIt =
  | { capability: Capability; kind: "link"; label: string; href: string; ask: string }
  | { capability: Capability; kind: "tab"; label: string; tab: string; ask: string }
  | { capability: Capability; kind: "health"; ask: string };

/** `null` for an item this build doesn't know: it still shows its detail, Check and guide. */
function doItFor(item: ConnectionItem, applicationId: string): DoIt | null {
  const wizard = (slug: ConnectStep) => connectStepHref(applicationId, slug);
  switch (item.key) {
    case "github_app":
      return {
        capability: "manage_github_integration",
        kind: "link",
        label: "Connect GitHub",
        href: "/settings/github",
        ask: "Ask an Admin to connect GitHub.",
      };
    case "repository_listed":
    case "repository_id":
      return {
        capability: "manage_applications",
        kind: "link",
        label: "Pick repository",
        href: wizard("repository"),
        ask: "Ask an Admin or Developer to pick the repository.",
      };
    case "setup_pull_request":
      return {
        capability: "manage_applications",
        kind: "link",
        label: "Request setup PR",
        href: wizard("setup-pr"),
        ask: "Ask an Admin or Developer to request the setup pull request.",
      };
    case "first_release":
      return {
        capability: "manage_applications",
        kind: "link",
        label: "Show register job",
        href: wizard("setup-pr"),
        ask: "Ask an Admin or Developer to register the first release.",
      };
    case "first_deployment":
      return {
        capability: "request_deployments",
        kind: "tab",
        label: "Open Releases",
        tab: "releases",
        ask: "Ask an Admin or Developer to request the first deployment.",
      };
    case "health_url":
      return {
        capability: "configure_environments",
        kind: "health",
        ask: "Ask an Admin to set the health URL.",
      };
    default:
      return null;
  }
}

/** What the last per-item Check found: the item's new status, or "error" when the refetch failed. */
export type CheckResult = ConnectionItem["status"] | "error";

export function StatusIcon({ status }: { status: ConnectionItem["status"] }) {
  if (status === "done") {
    return (
      <CheckCircle2 aria-hidden="true" className="size-5 text-emerald-600 dark:text-emerald-400" />
    );
  }
  if (status === "failed") {
    return <XCircle aria-hidden="true" className="size-5 text-red-600" />;
  }
  // A step that waits on the user is static: a spinner would say the app is working.
  return <Circle aria-hidden="true" className="size-5 text-muted-foreground" />;
}

export function itemLabel(item: ConnectionItem): string {
  const env = item.environment_type
    ? ` · ${environmentLabel(item.environment_type as Parameters<typeof environmentLabel>[0])}`
    : "";
  return `${labelFor(LABELS, item.key)}${env}`;
}

function HealthAction({ item, applicationId }: { item: ConnectionItem; applicationId: string }) {
  const environments = useQuery(applicationEnvironmentsQueryOptions(applicationId));
  const env = environments.data?.find((e) => e.id === item.environment_id);
  if (!item.environment_id) return null;
  const settings = `/applications/${applicationId}/environments/${item.environment_id}`;
  if (environments.isPending) {
    return <span className="text-sm text-muted-foreground">Loading environment…</span>;
  }
  // The environment list failed or doesn't have it: the settings page still sets the URL.
  if (!env) {
    return (
      <Button asChild size="sm">
        <Link href={settings}>Open environment settings</Link>
      </Button>
    );
  }
  if (!env.health_url) {
    return (
      <Button asChild size="sm">
        <Link href={settings}>Set health URL</Link>
      </Button>
    );
  }
  return (
    <>
      <HealthTest environmentId={env.id} disabled={false} />
      <Button asChild size="sm" variant="outline">
        <Link href={settings}>Edit URL</Link>
      </Button>
    </>
  );
}

/** One open (to do or failed) checklist item: detail, how to do it, and its actions. */
export function ChecklistItem({
  item,
  applicationId,
  checked,
  onCheck,
  onShowTab,
}: {
  item: ConnectionItem;
  applicationId: string;
  checked: CheckResult | null;
  onCheck: () => Promise<void>;
  onShowTab?: (tab: string) => void;
}) {
  const { data: me } = useQuery(meQueryOptions);
  const [checking, setChecking] = useState(false);
  const doIt = doItFor(item, applicationId);
  const allowed = doIt !== null && can(me?.role, doIt.capability);
  const steps = Object.hasOwn(HOW_TO, item.key) ? HOW_TO[item.key] : [];

  const body = (
    <>
      <p className="text-sm text-muted-foreground">{item.detail}</p>
      {item.fix_hint ? <p className="text-sm">{item.fix_hint}</p> : null}
    </>
  );

  return (
    <li data-item={item.key} className="flex gap-3">
      <span className="mt-0.5">
        <StatusIcon status={item.status} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <p className="text-sm font-medium">
          {itemLabel(item)}{" "}
          <span className="font-normal text-muted-foreground">
            {labelFor(STATUS_TEXT, item.status)}
          </span>
        </p>
        {item.status === "failed" ? (
          <div role="alert" className="flex flex-col gap-1 rounded-md border border-red-600/40 p-2">
            {body}
          </div>
        ) : (
          body
        )}
        {steps.length > 0 ? (
          <div className="text-sm">
            <p className="font-medium">How to do it</p>
            <ol className="list-decimal pl-5 text-muted-foreground">
              {steps.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          {doIt === null ? null : allowed ? (
            doIt.kind === "link" ? (
              <Button asChild size="sm">
                <Link href={doIt.href}>{doIt.label}</Link>
              </Button>
            ) : doIt.kind === "tab" ? (
              <Button size="sm" onClick={() => onShowTab?.(doIt.tab)}>
                {doIt.label}
              </Button>
            ) : (
              <HealthAction item={item} applicationId={applicationId} />
            )
          ) : (
            <span className="text-sm text-muted-foreground">{doIt.ask}</span>
          )}
          <Button
            size="sm"
            variant="outline"
            disabled={checking}
            aria-label={`Check ${itemLabel(item)}`}
            onClick={() => {
              setChecking(true);
              void onCheck().finally(() => setChecking(false));
            }}
          >
            Check
          </Button>
          {item.guide_url ? (
            <a
              href={guideHref(item.guide_url)}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 text-sm underline underline-offset-4"
            >
              Guide
              <ExternalLink aria-hidden="true" className="size-3" />
              <span className="sr-only">(opens GitHub in a new tab)</span>
            </a>
          ) : null}
        </div>
        <div role="status" className="text-sm">
          {checked === null
            ? null
            : checked === "error"
              ? "Couldn't check right now. Try again."
              : checked === "done"
                ? "Done ✓"
                : "Still to do"}
        </div>
      </div>
    </li>
  );
}
