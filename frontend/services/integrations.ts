import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type Integration = components["schemas"]["IntegrationOut"];
export type GitHubInstallCallback = components["schemas"]["GitHubInstallCallback"];

export type InstallationRepository = components["schemas"]["InstallationRepositoryOut"];

export const integrationsQueryKey = ["integrations"] as const;

/** The workspace's integrations, newest first (Admin; 403 for other roles). */
export function fetchIntegrations(): Promise<Integration[]> {
  return unwrap(api.GET("/api/v1/integrations"));
}

/** The installation the Settings page shows: the newest one that isn't disconnected. */
export function currentIntegration(items: Integration[] | undefined): Integration | undefined {
  return items?.find((item) => item.status !== "disconnected");
}

/** Polls while the shown installation waits for the worker to confirm it with GitHub. */
export function integrationsQueryOptions() {
  return queryOptions({
    queryKey: [...integrationsQueryKey, "list"],
    queryFn: fetchIntegrations,
    refetchInterval: (query) =>
      currentIntegration(query.state.data)?.status === "pending" ? 5000 : false,
  });
}

/** Where to install the GitHub App, or null when `GITHUB_APP_SLUG` isn't set (Admin). */
export function fetchInstallUrl(): Promise<string | null> {
  return unwrap(api.GET("/api/v1/integrations/github/install-url")).then((body) => body.url);
}

/** How often to ask again while there's no App yet (the API loads a new one within 15 s). */
export const INSTALL_URL_RETRY_MS = 5000;
/** Answers to wait for (about 30 s) before an instance with no App stops asking. */
export const INSTALL_URL_MAX_CHECKS = 7;

export function installUrlQueryOptions() {
  return queryOptions({
    queryKey: [...integrationsQueryKey, "install-url"],
    queryFn: fetchInstallUrl,
    // A link doesn't change once there, but "no App yet" can be outdated seconds later: an App
    // created from /setup is stored by the worker and loaded by the API within 15 s.
    staleTime: (query) => (query.state.data ? Infinity : 0),
    refetchInterval: (query) =>
      query.state.data === null && query.state.dataUpdateCount < INSTALL_URL_MAX_CHECKS
        ? INSTALL_URL_RETRY_MS
        : false,
  });
}

/**
 * Links the installation GitHub redirected back with (Admin). The worker then confirms it with
 * GitHub. Fails with 409 `installation_unavailable` or `integration_exists`.
 */
export function connectGitHub(body: GitHubInstallCallback): Promise<Integration> {
  return unwrap(api.POST("/api/v1/integrations/github/callback", { body }));
}

/** Disconnects (Admin): dispatches stop at once; the record stays as history. */
export function disconnectIntegration(integrationId: string): Promise<void> {
  return unwrap(
    api.DELETE("/api/v1/integrations/{integration_id}", {
      params: { path: { integration_id: integrationId } },
    }),
  ).then(() => undefined);
}

/**
 * Starts **Connect** (Admin): the App's install link with a fresh `state` the backend bound to
 * this session (single use, 10 minutes). Fails with 409 `github_app_not_configured`.
 */
export function startGitHubInstall(): Promise<string> {
  return unwrap(api.POST("/api/v1/integrations/github/install-state")).then((body) => body.url);
}

/**
 * What GitHub's redirect after an install carries (`?code=…&installation_id=…&setup_action=…
 * &state=…`): `none` without an installation id, `malformed` when a value isn't valid,
 * `update` for GitHub's own redirect after an Admin changed the installation there (no code or
 * state: nothing to link), `unverifiable` when the OAuth `code` or the `state` is missing (the
 * link didn't come from a Connect started here, or the App doesn't request OAuth during
 * install), otherwise the body to post. The patterns match the backend's.
 */
export type CallbackParams =
  | { kind: "none" }
  | { kind: "malformed" }
  | { kind: "update" }
  | { kind: "unverifiable"; installationId: number }
  | { kind: "ready"; body: GitHubInstallCallback };

export function parseCallbackParams(params: { get(name: string): string | null }): CallbackParams {
  const installationId = params.get("installation_id");
  if (installationId === null) return { kind: "none" };
  // At most 15 digits: every such id is a safe integer, so `Number` can't round it.
  if (!/^[1-9]\d{0,14}$/.test(installationId)) return { kind: "malformed" };
  const action = params.get("setup_action") ?? "install";
  if (action !== "install" && action !== "update") return { kind: "malformed" };
  const id = Number(installationId);
  const code = params.get("code");
  const state = params.get("state");
  if (code === null && state === null && action === "update") return { kind: "update" };
  if (code === null || state === null) return { kind: "unverifiable", installationId: id };
  if (!/^[A-Za-z0-9_-]{1,255}$/.test(code) || !/^[A-Za-z0-9_-]{16,128}$/.test(state)) {
    return { kind: "malformed" };
  }
  return { kind: "ready", body: { installation_id: id, setup_action: action, code, state } };
}

/** The backend's largest page; the picker filters this page in the browser. */
const REPOSITORIES_PAGE_SIZE = 100;

/** How often the list is read again while a refresh waits for the worker. */
export const REFRESH_POLL_MS = 3000;
/** After this long without a newer `synced_at`, the refresh counts as failed. */
export const REFRESH_TIMEOUT_MS = 60_000;

/** At most this many pages are read (1,000 repositories); `total` says when there are more. */
const REPOSITORIES_MAX_PAGES = 10;

/** An empty list that is still empty after this long is the answer, not a failure. */
export const EMPTY_REFRESH_MS = 9000;

export type RepositoryListing = { items: InstallationRepository[]; total: number };

/**
 * The repositories the installation can access, as last synced (Admin, Developer): every page
 * up to a cap. Fails with 409 `github_not_connected` when the workspace has no active
 * installation.
 */
export async function fetchRepositories(): Promise<RepositoryListing> {
  const items: InstallationRepository[] = [];
  let total = 0;
  for (let page = 1; page <= REPOSITORIES_MAX_PAGES; page++) {
    const body = await unwrap(
      api.GET("/api/v1/integrations/github/repositories", {
        params: { query: { page, page_size: REPOSITORIES_PAGE_SIZE } },
      }),
    );
    items.push(...body.items);
    total = body.total;
    if (body.items.length === 0 || items.length >= total) break;
  }
  return { items, total };
}

export function repositoriesQueryOptions() {
  return queryOptions({
    queryKey: [...integrationsQueryKey, "repositories"],
    queryFn: fetchRepositories,
  });
}

/** Asks the worker to list the installation's repositories again (Admin, Developer). */
export function refreshRepositories(): Promise<{ queued: boolean }> {
  return unwrap(api.POST("/api/v1/integrations/github/repositories/refresh"));
}

/** The most recent `synced_at` of the list (epoch milliseconds), or null for an empty list. */
export function newestSyncedAt(items: InstallationRepository[] | undefined): number | null {
  if (!items || items.length === 0) return null;
  return Math.max(...items.map((item) => Date.parse(item.synced_at)));
}

/** The installation's page on GitHub, where an Admin changes which repositories it may access. */
export function manageAccessUrl(installationId: number): string {
  return `https://github.com/settings/installations/${installationId}`;
}
