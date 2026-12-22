import { describeOutcome, describeReason } from "@/components/environments/health-test";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTimeSeconds } from "@/lib/format";
import { labelFor } from "@/lib/labels";
import type { HealthCheck } from "@/services/environments";

const KINDS: Record<string, string> = {
  scheduled: "Scheduled",
  verification: "Verification",
  test: "Test",
};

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
          const { label, Icon, failed } = describeOutcome(check.outcome);
          return (
            <TableRow key={check.id}>
              <TableCell>
                <time dateTime={check.checked_at}>{formatDateTimeSeconds(check.checked_at)}</time>
              </TableCell>
              <TableCell>{labelFor(KINDS, check.kind)}</TableCell>
              <TableCell>
                <span className="flex items-center gap-1.5">
                  <Icon className="size-4 shrink-0" aria-hidden />
                  {label}
                </span>
              </TableCell>
              <TableCell>{check.http_status ?? "-"}</TableCell>
              <TableCell>
                {check.response_time_ms !== null ? `${check.response_time_ms} ms` : "-"}
              </TableCell>
              <TableCell className="whitespace-normal">
                {failed ? describeReason(check.error) : ""}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
