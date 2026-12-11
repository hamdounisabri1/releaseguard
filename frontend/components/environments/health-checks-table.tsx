import { CheckCircle2, XCircle } from "lucide-react";

import { describeReason } from "@/components/environments/health-test";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTimeSeconds } from "@/lib/format";
import type { HealthCheck } from "@/services/environments";

const KINDS: Record<string, string> = {
  scheduled: "Scheduled",
  verification: "Verification",
  test: "Test",
};

function outcomeLabel(outcome: string): string {
  if (outcome === "pass") return "Passed";
  if (outcome === "blocked") return "Blocked";
  return "Failed";
}

/** Health check results, in the order given: icon and text for the outcome, never color alone. */
export function HealthChecksTable({ checks }: { checks: HealthCheck[] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Time</TableHead>
          <TableHead>Kind</TableHead>
          <TableHead>Outcome</TableHead>
          <TableHead>HTTP status</TableHead>
          <TableHead>Response</TableHead>
          <TableHead>Reason</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {checks.map((check) => {
          const pass = check.outcome === "pass";
          const Icon = pass ? CheckCircle2 : XCircle;
          return (
            <TableRow key={check.id}>
              <TableCell>
                <time dateTime={check.checked_at}>{formatDateTimeSeconds(check.checked_at)}</time>
              </TableCell>
              <TableCell>{KINDS[check.kind] ?? check.kind}</TableCell>
              <TableCell>
                <span className="flex items-center gap-1.5">
                  <Icon className="size-4 shrink-0" aria-hidden />
                  {outcomeLabel(check.outcome)}
                </span>
              </TableCell>
              <TableCell>{check.http_status ?? "-"}</TableCell>
              <TableCell>
                {check.response_time_ms !== null ? `${check.response_time_ms} ms` : "-"}
              </TableCell>
              <TableCell className="whitespace-normal">
                {pass ? "" : describeReason(check.error)}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
