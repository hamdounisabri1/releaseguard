import type { Metadata } from "next";

import { SetupWizard } from "@/components/setup/setup-wizard";

export const metadata: Metadata = { title: "Set up ReleaseGuard" };

// Outside the (app) route group and the proxy's cookie check: a fresh instance has no session yet.
export default function SetupPage() {
  return (
    <main className="flex min-h-svh items-center justify-center bg-muted/40 p-4">
      <SetupWizard />
    </main>
  );
}
