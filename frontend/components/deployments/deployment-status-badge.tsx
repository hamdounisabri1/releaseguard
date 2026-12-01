import { LoaderCircle } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { DEPLOYMENT_STATUS, type DeploymentStatus, type StatusTone } from "@/lib/deployment-status";
import { cn } from "@/lib/utils";

// Solid fills, so a deployment status never looks like the outlined health badge.
const TONE_CLASSES: Record<StatusTone, string> = {
  success: "border-transparent bg-emerald-600 text-white dark:bg-emerald-500 dark:text-emerald-950",
  warning: "border-transparent bg-amber-500 text-amber-950",
  danger: "border-transparent bg-red-600 text-white dark:bg-red-500",
  info: "border-transparent bg-blue-600 text-white dark:bg-blue-500",
  progress: "border-transparent bg-secondary text-secondary-foreground",
  neutral: "border-transparent bg-muted text-muted-foreground",
};

/** A deployment's status in the shared vocabulary; active states spin. */
export function DeploymentStatusBadge({ status }: { status: DeploymentStatus }) {
  const { label, tone } = DEPLOYMENT_STATUS[status];
  return (
    <Badge className={cn(TONE_CLASSES[tone])}>
      {tone === "progress" ? (
        <LoaderCircle aria-hidden="true" className="animate-spin motion-reduce:animate-none" />
      ) : null}
      <span className="sr-only">Deployment status: </span>
      {label}
    </Badge>
  );
}
