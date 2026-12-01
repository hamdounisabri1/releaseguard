import type { Metadata } from "next";
import { Suspense } from "react";

import { DeploymentDetails } from "@/components/deployments/deployment-details";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Deployment" };

// The id is only known at request time, so `useParams()` must sit behind a Suspense boundary
// (Cache Components; see frontend.md).
export default function DeploymentPage() {
  return (
    <Suspense fallback={<LoadingState label="Loading deployment…" />}>
      <DeploymentDetails />
    </Suspense>
  );
}
