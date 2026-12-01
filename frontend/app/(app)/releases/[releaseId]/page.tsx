import type { Metadata } from "next";
import { Suspense } from "react";

import { ReleaseDetails } from "@/components/releases/release-details";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Release" };

// The id is only known at request time, so `useParams()` must sit behind a Suspense boundary
// (Cache Components; see frontend.md).
export default function ReleasePage() {
  return (
    <Suspense fallback={<LoadingState label="Loading release…" />}>
      <ReleaseDetails />
    </Suspense>
  );
}
