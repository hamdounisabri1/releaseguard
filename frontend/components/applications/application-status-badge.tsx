import { Badge } from "@/components/ui/badge";
import { readableValue } from "@/lib/labels";
import type { Application } from "@/services/applications";

/** Active or Archived. An archived application keeps its history but takes no new work. */
export function ApplicationStatusBadge({ status }: { status: Application["status"] }) {
  if (status === "archived") return <Badge variant="secondary">Archived</Badge>;
  if (status === "active") return <Badge variant="outline">Active</Badge>;
  return (
    <Badge variant="outline" className="text-muted-foreground">
      {readableValue(status)}
    </Badge>
  );
}
