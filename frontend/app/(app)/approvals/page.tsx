import type { Metadata } from "next";

import { ApprovalsInbox } from "@/components/approvals/approvals-inbox";

export const metadata: Metadata = { title: "Approvals" };

export default function ApprovalsPage() {
  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Approvals</h1>
      <ApprovalsInbox />
    </>
  );
}
