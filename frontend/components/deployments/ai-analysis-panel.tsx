"use client";

import { useQuery } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";

import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { type AIReport, aiAnalysisQueryOptions } from "@/services/ai";

const CATEGORY_LABELS: Record<NonNullable<AIReport["category"]>, string> = {
  build: "Build",
  test: "Tests",
  dependency: "Dependencies",
  configuration: "Configuration",
  permissions: "Permissions",
  infrastructure: "Infrastructure",
  network: "Network",
  application_startup: "Application startup",
  health_check: "Health check",
  timeout: "Timeout",
  unknown: "Unknown",
};

const SEVERITY_LABELS: Record<NonNullable<AIReport["severity"]>, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
  critical: "Critical",
};

const UNAVAILABLE_REASONS: Record<string, string> = {
  timeout: "The AI provider took too long to answer.",
  refused: "The AI provider declined to analyze this failure.",
  truncated: "The AI provider's answer was cut off.",
  empty: "The AI provider returned no analysis.",
  provider_error: "The AI provider returned an error.",
  invalid_output: "The AI provider's answer didn't have the expected shape, so it was discarded.",
  logs_unavailable: "The failed job's log couldn't be read.",
};

function unavailableReason(code: string | null): string {
  return (code && UNAVAILABLE_REASONS[code]) || "No analysis could be produced.";
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-1">
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}

function Report({ report }: { report: AIReport }) {
  if (report.status === "unavailable") {
    return (
      <div role="status" className="flex flex-col gap-1 rounded-lg border bg-muted/40 p-4 text-sm">
        <p className="font-medium">Analysis unavailable</p>
        <p>{unavailableReason(report.error_code)}</p>
      </div>
    );
  }
  const evidence = report.evidence ?? [];
  const recommendations = report.recommendations ?? [];
  return (
    <div className="flex flex-col gap-4 text-sm">
      <p className="break-words">{report.summary}</p>
      <dl className="flex flex-wrap gap-x-6 gap-y-2">
        <div className="flex flex-col gap-0.5">
          <dt className="text-xs text-muted-foreground">Category</dt>
          <dd>{report.category ? CATEGORY_LABELS[report.category] : "Unknown"}</dd>
        </div>
        <div className="flex flex-col gap-0.5">
          <dt className="text-xs text-muted-foreground">Severity</dt>
          <dd>
            <Badge variant="secondary">
              {report.severity ? SEVERITY_LABELS[report.severity] : "Unknown"}
            </Badge>
          </dd>
        </div>
      </dl>
      <Section title="AI-generated hypothesis">
        <p className="break-words">{report.probable_cause ?? "None given."}</p>
      </Section>
      <Section title="Evidence">
        {evidence.length === 0 ? (
          <p className="text-muted-foreground">No excerpts</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {evidence.map((excerpt, index) => (
              <li key={index}>
                <pre className="rounded-md bg-muted p-2 font-mono text-xs break-words whitespace-pre-wrap">
                  <code>{excerpt}</code>
                </pre>
              </li>
            ))}
          </ul>
        )}
      </Section>
      <Section title="Recommendations">
        {recommendations.length === 0 ? (
          <p className="text-muted-foreground">None</p>
        ) : (
          <ol className="list-decimal pl-5">
            {recommendations.map((item, index) => (
              <li key={index} className="break-words">
                {item}
              </li>
            ))}
          </ol>
        )}
      </Section>
    </div>
  );
}

/**
 * AI failure analysis of a Failed or Unhealthy deployment. Read-only and labelled as AI-generated:
 * it never changes the deployment, and a failed or unavailable analysis never replaces the page.
 */
export function AIAnalysisPanel({ deploymentId }: { deploymentId: string }) {
  const query = useQuery(aiAnalysisQueryOptions(deploymentId));
  const data = query.data;
  const report = data?.report ?? null;

  let body: React.ReactNode;
  if (query.isPending) {
    body = <LoadingState label="Loading AI analysis…" rows={2} />;
  } else if (data === undefined) {
    body = <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  } else if (!data.enabled) {
    body = (
      <EmptyState
        icon={Sparkles}
        title="AI assistant isn't configured"
        description="An administrator can enable it on the server. Deployments don't depend on it."
      />
    );
  } else if (report === null) {
    body = (
      <EmptyState
        icon={Sparkles}
        title="No analysis yet"
        description="An analysis appears here once the failure has been examined."
      />
    );
  } else {
    body = <Report report={report} />;
  }

  return (
    <Card>
      <CardHeader className="gap-2">
        <CardTitle className="flex flex-wrap items-center gap-2">
          <h2>AI analysis</h2>
          <Badge variant="outline">AI-generated · read-only</Badge>
        </CardTitle>
        <p className="text-xs text-muted-foreground">
          Suggestions only: this analysis never changes the deployment.
        </p>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {body}
        {report && report.status === "ok" ? (
          <p className="text-xs text-muted-foreground">
            {report.model_provider} · {report.model_id} · {formatDateTime(report.created_at)}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}
