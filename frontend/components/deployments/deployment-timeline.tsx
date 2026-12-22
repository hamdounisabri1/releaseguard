import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { formatDateTimeSeconds } from "@/lib/format";
import { labelFor } from "@/lib/labels";
import type { DeploymentEvent } from "@/services/deployments";

const SOURCES: Record<DeploymentEvent["source"], string> = {
  user: "by a person",
  policy: "by the environment policy",
  webhook: "by GitHub",
  worker: "by ReleaseGuard",
};

function who(event: DeploymentEvent): string {
  return event.actor_name ? `by ${event.actor_name}` : labelFor(SOURCES, event.source);
}

/** The deployment's state changes, oldest first, from `deployment_events`. */
export function DeploymentTimeline({ events }: { events: DeploymentEvent[] }) {
  if (events.length === 0) {
    return <p className="text-sm text-muted-foreground">No state changes recorded yet.</p>;
  }
  return (
    <ol aria-label="State timeline" className="relative flex flex-col gap-4 border-l pl-5">
      {events.map((event) => (
        <li key={event.id} className="relative flex flex-col gap-1">
          <span
            aria-hidden="true"
            className="absolute top-1.5 -left-[25px] size-2.5 rounded-full border-2 border-background bg-muted-foreground"
          />
          <div className="flex flex-wrap items-center gap-2">
            <DeploymentStatusBadge status={event.to_status} />
            <span className="text-sm text-muted-foreground">
              {event.from_status === null ? "Created " : ""}
              {who(event)}
            </span>
          </div>
          <time dateTime={event.created_at} className="text-xs text-muted-foreground">
            {formatDateTimeSeconds(event.created_at)}
          </time>
        </li>
      ))}
    </ol>
  );
}
