import type { Metadata } from "next";
import { Suspense } from "react";

import { GitHubIntegrationSettings } from "@/components/settings/github-integration";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "GitHub settings" };

// GitHub redirects here (the App's Setup URL) with `?installation_id=…`; `useSearchParams()`
// is request-time, so it sits behind a Suspense boundary (Cache Components; see frontend.md).
export default function GitHubSettingsPage() {
  return (
    <Suspense fallback={<LoadingState label="Loading GitHub integration…" />}>
      <GitHubIntegrationSettings />
    </Suspense>
  );
}
