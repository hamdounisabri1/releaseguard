import { Badge } from "@/components/ui/badge";
import type { Release } from "@/services/releases";

const LABELS: Record<Release["source"], string> = { ci: "CI", manual: "Manual" };

/** How the release was registered: by its CI run (OIDC) or by hand. */
export function ReleaseSourceBadge({ source }: { source: Release["source"] }) {
  return <Badge variant="outline">{LABELS[source]}</Badge>;
}
