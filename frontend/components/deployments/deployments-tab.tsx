"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { DeploymentsTable } from "@/components/deployments/deployments-table";
import { byPromotionOrder, environmentLabel } from "@/components/environments/environment-labels";
import { Button } from "@/components/ui/button";
import { applicationEnvironmentsQueryOptions } from "@/services/applications";

/** The application's recent deployments, optionally for one environment. */
export function DeploymentsTab({ applicationId }: { applicationId: string }) {
  const [environmentId, setEnvironmentId] = useState<string | undefined>(undefined);
  // Only for the filter buttons; the table shows its own loading and error states.
  const environments = useQuery(applicationEnvironmentsQueryOptions(applicationId));
  const choices = [...(environments.data ?? [])].sort(byPromotionOrder);

  return (
    <>
      {choices.length > 0 ? (
        <div role="group" aria-label="Environment" className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant={environmentId === undefined ? "secondary" : "ghost"}
            aria-pressed={environmentId === undefined}
            onClick={() => setEnvironmentId(undefined)}
          >
            All environments
          </Button>
          {choices.map((env) => (
            <Button
              key={env.id}
              size="sm"
              variant={environmentId === env.id ? "secondary" : "ghost"}
              aria-pressed={environmentId === env.id}
              onClick={() => setEnvironmentId(env.id)}
            >
              {environmentLabel(env.environment_type)}
            </Button>
          ))}
        </div>
      ) : null}
      <DeploymentsTable
        filters={{ applicationId, environmentId }}
        emptyDescription="A deployment appears here when a release is deployed, automatically or on request."
      />
    </>
  );
}
