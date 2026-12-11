import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { Environment } from "@/services/applications";
import type { components } from "@/types/api";

export type EnvironmentUpdate = components["schemas"]["EnvironmentUpdate"];
export type HealthTestResult = components["schemas"]["HealthTestOut"];
export type HealthTestQueued = components["schemas"]["HealthTestQueuedOut"];

/** Queues one test of the stored health URL (Admin). 409 `health_url_missing`, 403 for others. */
export function testEnvironmentHealth(environmentId: string): Promise<HealthTestQueued> {
  return unwrap(
    api.POST("/api/v1/environments/{environment_id}/health/test", {
      params: { path: { environment_id: environmentId } },
    }),
  );
}

/** The newest test result, or null when the URL was never tested. */
export function fetchLastHealthTest(environmentId: string): Promise<HealthTestResult | null> {
  return unwrap(
    api.GET("/api/v1/environments/{environment_id}/health/test", {
      params: { path: { environment_id: environmentId } },
    }),
  );
}

export function lastHealthTestQueryKey(environmentId: string) {
  return ["environments", environmentId, "health-test"] as const;
}

/** Polls every 2 s while `pendingSince` is set and the newest result is older than it. */
export function lastHealthTestQueryOptions(environmentId: string, pendingSince: string | null) {
  return queryOptions({
    queryKey: lastHealthTestQueryKey(environmentId),
    queryFn: () => fetchLastHealthTest(environmentId),
    refetchInterval: (query) => {
      if (pendingSince === null) return false;
      const data = query.state.data;
      if (data && new Date(data.checked_at) >= new Date(pendingSince)) return false;
      return 2000;
    },
  });
}

export type HealthCheck = components["schemas"]["HealthCheckOut"];

export type HealthCheckOptions = {
  /** Only the checks made while verifying this deployment. */
  deploymentId?: string;
  /** Only this kind of check (default: scheduled and verification). */
  kind?: components["schemas"]["HealthCheckKind"];
  /** 1 to 100; the API's default is 50. */
  limit?: number;
};

/** Scheduled and verification checks (never test ones), newest first. */
export function fetchHealthChecks(
  environmentId: string,
  options: HealthCheckOptions = {},
): Promise<HealthCheck[]> {
  return unwrap(
    api.GET("/api/v1/environments/{environment_id}/health-checks", {
      params: {
        path: { environment_id: environmentId },
        query: { deployment_id: options.deploymentId, kind: options.kind, limit: options.limit },
      },
    }),
  );
}

export function healthChecksQueryOptions(
  environmentId: string,
  options: HealthCheckOptions & { refetchInterval?: number | false } = {},
) {
  const { refetchInterval, ...filters } = options;
  return queryOptions({
    queryKey: ["environments", environmentId, "health-checks", filters] as const,
    queryFn: () => fetchHealthChecks(environmentId, filters),
    refetchInterval: refetchInterval ?? false,
  });
}

/** One environment; 404 for an unknown id or another workspace's. */
export function fetchEnvironment(environmentId: string): Promise<Environment> {
  return unwrap(
    api.GET("/api/v1/environments/{environment_id}", {
      params: { path: { environment_id: environmentId } },
    }),
  );
}

export function environmentQueryKey(environmentId: string) {
  return ["environments", environmentId] as const;
}

export function environmentQueryOptions(environmentId: string) {
  return queryOptions({
    queryKey: environmentQueryKey(environmentId),
    queryFn: () => fetchEnvironment(environmentId),
  });
}

/**
 * Changes health-check timing and the verification rule (Admin only). Only the fields sent
 * change. Fails with 403 for other roles or 422 `validation_error` (out-of-range values).
 */
export function updateEnvironment(
  environmentId: string,
  body: EnvironmentUpdate,
): Promise<Environment> {
  return unwrap(
    api.PATCH("/api/v1/environments/{environment_id}", {
      params: { path: { environment_id: environmentId } },
      body,
    }),
  );
}
