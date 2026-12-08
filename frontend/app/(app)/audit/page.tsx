import type { Metadata } from "next";
import { Suspense } from "react";

import { AuditLogTable } from "@/components/audit/audit-log-table";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Audit log" };

// `useSearchParams()` is only known at request time, so it sits behind Suspense (frontend.md).
export default function AuditPage() {
  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Audit log</h1>
      <Suspense fallback={<LoadingState label="Loading audit log…" />}>
        <AuditLogTable />
      </Suspense>
    </>
  );
}
