import type { Metadata } from "next";

import { AcceptInvite } from "@/components/invite/accept-invite";

export const metadata: Metadata = { title: "Join ReleaseGuard" };

// Outside the (app) route group and the proxy's cookie check: the invited person has no account yet.
export default function InvitePage() {
  return (
    <main className="flex min-h-svh items-center justify-center bg-muted/40 p-4">
      <AcceptInvite />
    </main>
  );
}
