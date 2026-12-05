import type { Metadata } from "next";
import { Suspense } from "react";

import { ConnectWizard } from "@/components/applications/connect-wizard";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Connect repository" };

// The id is only known at request time, so `useParams()` sits behind a Suspense boundary.
export default function ConnectRepositoryPage() {
  return (
    <Suspense fallback={<LoadingState label="Loading…" />}>
      <ConnectWizard />
    </Suspense>
  );
}
