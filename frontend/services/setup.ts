import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { Me } from "@/services/auth";
import type { components } from "@/types/api";

export type SetupRequest = components["schemas"]["SetupRequest"];
export type ManifestStartOut = components["schemas"]["ManifestStartOut"];
export type GitHubAppStatus = components["schemas"]["GitHubAppStatusOut"];

export const setupStatusQueryKey = ["setup", "status"] as const;
export const githubAppQueryKey = ["setup", "github-app"] as const;

/** Resolves while first-run setup is open; rejects with 404 `not_found` once it is done. */
export function fetchSetupStatus(): Promise<{ setup_required: true }> {
  return unwrap(api.GET("/api/v1/setup/status"));
}

export function setupStatusQueryOptions() {
  // A 404 is the answer ("done"), not a failure to retry.
  return queryOptions({
    queryKey: setupStatusQueryKey,
    queryFn: fetchSetupStatus,
    retry: false,
    staleTime: Infinity,
  });
}

/** Creates the workspace and its Admin; the response sets the session cookie. */
export function completeSetup(body: SetupRequest): Promise<Me> {
  return unwrap(api.POST("/api/v1/setup", { body }));
}

/** Whether the GitHub App can be created here, and the last attempt (Admin). */
export function fetchGitHubAppStatus(): Promise<GitHubAppStatus> {
  return unwrap(api.GET("/api/v1/integrations/github/app"));
}

/** Polls every 3 s while the worker converts the manifest code. */
export function githubAppQueryOptions(enabled = true) {
  return queryOptions({
    queryKey: githubAppQueryKey,
    queryFn: fetchGitHubAppStatus,
    enabled,
    refetchInterval: (query) =>
      query.state.data?.registration?.status === "converting" ? 3000 : false,
  });
}

/** Starts the manifest flow for a personal account (`organization` null) or an organization. */
export function startManifest(organization: string | null): Promise<ManifestStartOut> {
  return unwrap(
    api.POST("/api/v1/integrations/github/app/manifest", {
      body: organization ? { organization } : null,
    }),
  );
}

/** Hands GitHub's `code` and our `state` to the backend; the worker then converts the code. */
export function sendManifestCallback(body: { code: string; state: string }): Promise<unknown> {
  return unwrap(api.POST("/api/v1/integrations/github/app/callback", { body }));
}

export type ManifestParams =
  | { kind: "missing" }
  | { kind: "malformed" }
  | { kind: "ready"; body: { code: string; state: string } };

/** `?code=&state=` from GitHub's redirect; the patterns match the backend's. */
export function parseManifestParams(params: { get(name: string): string | null }): ManifestParams {
  const code = params.get("code");
  const state = params.get("state");
  if (code === null || state === null) return { kind: "missing" };
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(code) || !/^[A-Za-z0-9_-]{16,128}$/.test(state)) {
    return { kind: "malformed" };
  }
  return { kind: "ready", body: { code, state } };
}

/** The slug a workspace name suggests: lowercase letters, digits and single hyphens. */
export function slugFromName(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63)
    .replace(/-+$/g, "");
}
