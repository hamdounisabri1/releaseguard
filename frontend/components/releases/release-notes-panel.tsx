"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Sparkles } from "lucide-react";

import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";
import {
  type AIReleaseNotes,
  releaseNotesQueryKey,
  releaseNotesQueryOptions,
  requestReleaseNotes,
} from "@/services/ai";
import { ApiError } from "@/services/api";
import { meQueryOptions } from "@/services/auth";

const UNAVAILABLE_REASONS: Record<string, string> = {
  timeout: "The AI provider took too long to answer.",
  refused: "The AI provider declined to write notes for this release.",
  truncated: "The AI provider's answer was cut off.",
  empty: "The AI provider returned no notes.",
  provider_error: "The AI provider returned an error.",
  invalid_output: "The AI provider's answer didn't have the expected shape, so it was discarded.",
};

function unavailableReason(code: string | null): string {
  return code && Object.hasOwn(UNAVAILABLE_REASONS, code)
    ? UNAVAILABLE_REASONS[code]
    : "No notes could be produced.";
}

function requestErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 403) return "Only Admins and Developers can generate release notes.";
  if (error.status === 409 && error.code === "ai_disabled") {
    return "The AI assistant isn't configured on this server.";
  }
  return error.message;
}

function Notes({ notes }: { notes: AIReleaseNotes }) {
  if (notes.status === "unavailable") {
    return (
      <div role="status" className="flex flex-col gap-1 rounded-lg border bg-muted/40 p-4 text-sm">
        <p className="font-medium">Release notes unavailable</p>
        <p>{unavailableReason(notes.error_code)}</p>
      </div>
    );
  }
  const highlights = notes.highlights ?? [];
  return (
    <div className="flex flex-col gap-3 text-sm">
      <h3 className="font-medium break-words">{notes.title}</h3>
      <p className="break-words whitespace-pre-wrap">{notes.summary}</p>
      {highlights.length > 0 ? (
        <ul className="list-disc pl-5">
          {highlights.map((item, index) => (
            <li key={index} className="break-words">
              {item}
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-xs text-muted-foreground">
        {notes.model_provider} · {notes.model_id} · {formatDateTime(notes.created_at)}
      </p>
    </div>
  );
}

/**
 * AI-drafted release notes. Read-only and labelled as AI-generated: it never replaces the notes
 * CI sent with the release, and a failed or unavailable draft never replaces the page.
 */
export function ReleaseNotesPanel({ releaseId }: { releaseId: string }) {
  const query = useQuery(releaseNotesQueryOptions(releaseId));
  const me = useQuery(meQueryOptions);
  const queryClient = useQueryClient();
  const generate = useMutation({
    mutationFn: () => requestReleaseNotes(releaseId),
    onSuccess: (view) => queryClient.setQueryData(releaseNotesQueryKey(releaseId), view),
  });
  const data = query.data;
  const notes = data?.notes ?? null;
  const allowed = can(me.data?.role, "register_releases");

  let body: React.ReactNode;
  let controls: React.ReactNode = null;
  if (query.isPending) {
    body = <LoadingState label="Loading AI release notes…" rows={2} />;
  } else if (data === undefined) {
    body = <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  } else if (!data.enabled) {
    body = (
      <EmptyState
        icon={Sparkles}
        title="AI assistant isn't configured"
        description="An administrator can enable it on the server. Releases don't depend on it."
      />
    );
  } else if (data.in_progress) {
    body = (
      <>
        <div
          role="status"
          aria-live="polite"
          className="flex items-center gap-2 rounded-lg border bg-muted/40 p-4 text-sm"
        >
          <Loader2 className="size-4 animate-spin" aria-hidden />
          <span>Generating…</span>
        </div>
        {notes ? (
          <section className="flex flex-col gap-2">
            <h3 className="text-xs font-medium text-muted-foreground">Previous draft</h3>
            <Notes notes={notes} />
          </section>
        ) : null}
      </>
    );
  } else if (notes === null) {
    body = (
      <EmptyState
        icon={Sparkles}
        title="No AI release notes yet"
        description="A draft appears here once someone generates one."
      />
    );
  } else {
    body = <Notes notes={notes} />;
  }

  // Until the role is known, show no controls: neither the button nor the permission note.
  if (data?.enabled && !data.in_progress && me.data !== undefined) {
    controls = allowed ? (
      <div className="flex flex-col items-start gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={generate.isPending}
          onClick={() => generate.mutate()}
        >
          {notes?.status === "ok" ? "Regenerate" : "Generate release notes"}
        </Button>
        {generate.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {requestErrorMessage(generate.error)}
          </p>
        ) : null}
      </div>
    ) : (
      <p className="text-xs text-muted-foreground">
        Only Admins and Developers can generate release notes.
      </p>
    );
  }

  return (
    <Card>
      <CardHeader className="gap-2">
        <CardTitle className="flex flex-wrap items-center gap-2">
          <h2>AI release notes</h2>
          <Badge variant="outline">AI-generated · read-only</Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {body}
        {controls}
      </CardContent>
    </Card>
  );
}
