import type { Metadata } from "next";
import { Suspense } from "react";

import { GitHubAppCallbackPage } from "@/components/setup/github-app-callback";
import { LoadingState } from "@/components/states/loading-state";

export const metadata: Metadata = { title: "Create the GitHub App" };

// GitHub's `redirect_url` after the manifest. The session cookie is needed, so the proxy still
// checks it; the callback reads `?code&state` (request-time), hence the Suspense boundary.
export default function GitHubAppCallbackRoute() {
  return (
    <main className="flex min-h-svh items-center justify-center bg-muted/40 p-4">
      <Suspense
        fallback={
          <div className="w-full max-w-md">
            <LoadingState label="Finishing the GitHub App…" rows={1} />
          </div>
        }
      >
        <GitHubAppCallbackPage />
      </Suspense>
    </main>
  );
}
