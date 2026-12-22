"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/services/api";
import {
  environmentQueryKey,
  type HealthTestResult,
  lastHealthTestQueryKey,
  lastHealthTestQueryOptions,
  testEnvironmentHealth,
} from "@/services/environments";

const REASONS: Record<string, string> = {
  address_not_allowed: "the address is private or not allowed, so ReleaseGuard refused it",
  unresolvable: "the host name could not be resolved",
  scheme_not_allowed: "only http and https URLs are allowed",
  userinfo_not_allowed: "the URL must not contain a user name or password",
  no_host: "the URL has no host name",
  invalid_host: "the host name is not valid",
  invalid_port: "the port is not valid",
  invalid_url: "the URL is not valid",
  timeout: "the server did not answer in time",
  connection_error: "the connection failed",
  redirect_refused: "the server redirected, and redirects are not followed",
  unexpected_status: "the server answered with an unexpected status",
  invalid_status: "the server sent an invalid status",
};

/** How long to wait for a result after the request before giving up. */
export const TEST_GIVE_UP_MS = 60_000;

const START_ERRORS: Record<string, string> = {
  health_url_missing: "Save a health URL first, then test it.",
  application_archived: "This application is archived, so its health URL can't be tested.",
};

function startErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return "Only an Admin can test a health URL.";
    const known = START_ERRORS[error.code];
    if (known) return known;
    return error.message;
  }
  return "Couldn't start the test. Try again.";
}

export function describeReason(error: string | null): string {
  if (!error) return "";
  return REASONS[error] ?? error.replaceAll("_", " ");
}

/** A check's outcome; one this build doesn't know is neither a pass nor a failure. */
export function describeOutcome(outcome: string) {
  if (outcome === "pass") return { label: "Passed", Icon: CheckCircle2, failed: false };
  if (outcome === "blocked") return { label: "Blocked", Icon: XCircle, failed: true };
  if (outcome === "fail") return { label: "Failed", Icon: XCircle, failed: true };
  return { label: "Unknown", Icon: Circle, failed: false };
}

/** The last test result: icon and text, never color alone. */
export function HealthTestResultLine({ result }: { result: HealthTestResult }) {
  const { label, Icon, failed } = describeOutcome(result.outcome);
  const details = [
    result.http_status !== null ? `status ${result.http_status}` : null,
    result.response_time_ms !== null ? `${result.response_time_ms} ms` : null,
  ].filter(Boolean);
  return (
    <p
      className="flex items-center gap-2 text-sm"
      role={failed ? "alert" : "status"}
      data-testid="health-test-result"
    >
      <Icon className="size-4 shrink-0" aria-hidden />
      <span>
        {label}
        {details.length > 0 ? ` (${details.join(", ")})` : ""}
        {failed && result.error ? `: ${describeReason(result.error)}` : ""}
      </span>
    </p>
  );
}

/** Test button plus the newest result for one environment (Admin only; the caller gates it). */
export function HealthTest({
  environmentId,
  disabled,
  disabledReason,
}: {
  environmentId: string;
  disabled: boolean;
  disabledReason?: string;
}) {
  const queryClient = useQueryClient();
  const [pendingSince, setPendingSince] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const last = useQuery(lastHealthTestQueryOptions(environmentId, pendingSince));
  const finished =
    pendingSince !== null &&
    last.data !== undefined &&
    last.data !== null &&
    new Date(last.data.checked_at) >= new Date(pendingSince);
  const running = pendingSince !== null && !finished;

  // Stop waiting after a bounded time: the URL may have changed, the job may be dead.
  useEffect(() => {
    if (!running) return;
    const timer = setTimeout(() => {
      setPendingSince(null);
      setNotice("No result yet: the test did not finish. Try again.");
    }, TEST_GIVE_UP_MS);
    return () => clearTimeout(timer);
  }, [running]);

  // A finished test changes the checklist and the environment: refresh both.
  useEffect(() => {
    if (!finished) return;
    void queryClient.invalidateQueries({ queryKey: environmentQueryKey(environmentId) });
    void queryClient.invalidateQueries({
      predicate: (q) => q.queryKey[q.queryKey.length - 1] === "connection",
    });
  }, [finished, queryClient, environmentId]);

  const start = useMutation({
    mutationFn: () => testEnvironmentHealth(environmentId),
    onMutate: () => setNotice(null),
    onSuccess: (queued) => {
      if (!queued.queued) {
        setNotice("A check is already running. Try again shortly.");
        return;
      }
      setPendingSince(queued.requested_at);
      void queryClient.invalidateQueries({ queryKey: lastHealthTestQueryKey(environmentId) });
    },
  });

  const blocked = disabled || running || start.isPending;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-3">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={blocked}
          title={disabled ? disabledReason : undefined}
          onClick={() => start.mutate()}
        >
          {running || start.isPending ? (
            <Loader2 className="size-4 animate-spin" aria-hidden />
          ) : null}
          {running ? "Testing…" : "Test"}
        </Button>
        {disabled && disabledReason ? (
          <span className="text-xs text-muted-foreground">{disabledReason}</span>
        ) : null}
      </div>
      {start.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {startErrorMessage(start.error)}
        </p>
      ) : null}
      {notice ? <p className="text-sm text-muted-foreground">{notice}</p> : null}
      {!running && last.data ? <HealthTestResultLine result={last.data} /> : null}
    </div>
  );
}
