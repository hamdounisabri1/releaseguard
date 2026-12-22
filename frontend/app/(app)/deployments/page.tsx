import type { Metadata } from "next";
import { Suspense } from "react";

import { DeploymentsHistory } from "@/components/deployments/deployments-history";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Deployments" };

// `useSearchParams()` is only known at request time, so it sits behind Suspense (frontend.md).
export default function DeploymentsPage() {
  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Deployments</h1>
      <Suspense fallback={<LoadingState label="Loading deployments…" />}>
        <DeploymentsHistory />
      </Suspense>
    </>
  );
}
