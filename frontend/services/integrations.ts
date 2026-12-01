import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type Integration = components["schemas"]["IntegrationOut"];
export type GitHubInstallCallback = components["schemas"]["GitHubInstallCallback"];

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

export function installUrlQueryOptions() {
  return queryOptions({
    queryKey: [...integrationsQueryKey, "install-url"],
    queryFn: fetchInstallUrl,
    staleTime: Infinity,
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
 * The `?installation_id=…&setup_action=…` GitHub appends to the Setup URL, or null when absent
 * or malformed (only digits and the two known actions pass).
 */
export function parseSetupParams(
  installationId: string | null,
  setupAction: string | null,
): GitHubInstallCallback | null {
  // At most 15 digits: every such id is a safe integer, so `Number` can't round it.
  if (installationId === null || !/^[1-9]\d{0,14}$/.test(installationId)) return null;
  const action = setupAction ?? "install";
  if (action !== "install" && action !== "update") return null;
  return { installation_id: Number(installationId), setup_action: action };
}

const INSTALL_STATE_KEY = "rg_github_install_state";

/**
 * Starts an install from this tab: a random `state` goes on the install link and into this
 * tab's `sessionStorage`. GitHub echoes `state` back to the Setup URL, and only a matching one
 * lets the page link the installation without asking (`claimInstallState`).
 */
export function installLinkWithState(installUrl: string): string {
  const state = crypto.randomUUID();
  try {
    sessionStorage.setItem(INSTALL_STATE_KEY, state);
  } catch {
    // Storage blocked: the page will ask for confirmation instead.
  }
  const url = new URL(installUrl);
  url.searchParams.set("state", state);
  return url.toString();
}

/** Whether `returned` is the state this tab put on its install link. One use only. */
export function claimInstallState(returned: string | null): boolean {
  let expected: string | null = null;
  try {
    expected = sessionStorage.getItem(INSTALL_STATE_KEY);
    sessionStorage.removeItem(INSTALL_STATE_KEY);
  } catch {
    return false;
  }
  return expected !== null && returned !== null && expected === returned;
}
