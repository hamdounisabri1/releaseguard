import { readableValue } from "@/lib/labels";
import type { components } from "@/types/api";

export type DeploymentStatus = components["schemas"]["DeploymentStatus"];

export type StatusTone = "success" | "warning" | "danger" | "info" | "progress" | "neutral";

/**
 * The one status vocabulary and color map for deployments (guide §8, frontend.md). Environment
 * health has its own badge (`HealthBadge`), kept visually apart from these.
 */
export const DEPLOYMENT_STATUS: Readonly<
  Record<DeploymentStatus, { label: string; tone: StatusTone }>
> = {
  awaiting_approval: { label: "Awaiting approval", tone: "info" },
  queued: { label: "Queued", tone: "progress" },
  deploying: { label: "Deploying", tone: "progress" },
  verifying: { label: "Verifying", tone: "progress" },
  succeeded: { label: "Succeeded", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  unhealthy: { label: "Unhealthy", tone: "warning" },
  rejected: { label: "Rejected", tone: "neutral" },
  expired: { label: "Expired", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

/** Label and tone of a status; one this build doesn't know is neutral, under its own name. */
export function deploymentStatus(status: string): { label: string; tone: StatusTone } {
  return Object.hasOwn(DEPLOYMENT_STATUS, status)
    ? DEPLOYMENT_STATUS[status as DeploymentStatus]
    : { label: readableValue(status), tone: "neutral" };
}

/** Queued, Deploying or Verifying: the states the worker or GitHub still moves on. */
export function isActiveStatus(status: DeploymentStatus): boolean {
  return deploymentStatus(status).tone === "progress";
}

/** How often to refetch a deployment shown on screen. */
export const DEPLOYMENT_POLL_MS = 3000;

/** Poll while the deployment is active; stop (`false`) once it waits for a person or has ended. */
export function deploymentPollInterval(status: DeploymentStatus | undefined): number | false {
  return status !== undefined && isActiveStatus(status) ? DEPLOYMENT_POLL_MS : false;
}
