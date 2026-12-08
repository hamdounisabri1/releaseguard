import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type AuditLog = components["schemas"]["AuditLogOut"];
export type AuditLogPage = components["schemas"]["Page_AuditLogOut_"];

export type AuditFilters = {
  targetType?: string;
  targetId?: string;
  actor?: string;
  page?: number;
};

export const AUDIT_PAGE_SIZE = 20;

/** The audit trail, newest first. Another workspace's target or actor matches nothing. */
export function fetchAuditLogs(filters: AuditFilters): Promise<AuditLogPage> {
  return unwrap(
    api.GET("/api/v1/audit-logs", {
      params: {
        query: {
          target_type: filters.targetType,
          target_id: filters.targetId,
          actor: filters.actor,
          page: filters.page,
          page_size: AUDIT_PAGE_SIZE,
        },
      },
    }),
  );
}

export function auditLogsQueryOptions(filters: AuditFilters) {
  return queryOptions({
    queryKey: ["audit-logs", filters],
    queryFn: () => fetchAuditLogs(filters),
  });
}
