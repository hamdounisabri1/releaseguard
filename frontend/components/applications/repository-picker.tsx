"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Loader2, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import { meQueryOptions } from "@/services/auth";
import {
  currentIntegration,
  type InstallationRepository,
  integrationsQueryOptions,
  manageAccessUrl,
  EMPTY_REFRESH_MS,
  newestSyncedAt,
  REFRESH_POLL_MS,
  REFRESH_TIMEOUT_MS,
  refreshRepositories,
  repositoriesQueryOptions,
  type RepositoryListing,
} from "@/services/integrations";

const NOT_CONNECTED = "github_not_connected";

/** Why a row can't be picked, or null when it can. */
export function unavailableReason(repo: InstallationRepository): string | null {
  if (repo.archived) return "Archived on GitHub";
  if (repo.application_id) return "Already used by an application";
  return null;
}

/** Whether the search text (owner/name, any case) matches the repository. */
export function matchesRepository(repo: InstallationRepository, search: string): boolean {
  const needle = search.trim().toLowerCase();
  return needle === "" || repo.full_name.toLowerCase().includes(needle);
}

/**
 * The synced repository list for the picker, plus Refresh: it asks the worker to list again,
 * then reads the list every few seconds until the newest `synced_at` changes (an error after
 * a minute). A failed refresh keeps the last list.
 */
export function useRepositoryList(enabled: boolean) {
  const queryClient = useQueryClient();
  const [waiting, setWaiting] = useState<{ baseline: number | null } | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const query = useQuery({
    ...repositoriesQueryOptions(),
    enabled,
    refetchInterval: (q) =>
      waiting !== null && newestSyncedAt(q.state.data?.items) === waiting.baseline
        ? REFRESH_POLL_MS
        : false,
  });
  const refresh = useMutation({ mutationFn: refreshRepositories });
  const { mutate } = refresh;

  useEffect(() => {
    if (waiting === null) return;
    // An empty list that stays empty is a valid answer: end the wait sooner, with no error.
    const wait = waiting.baseline === null ? EMPTY_REFRESH_MS : REFRESH_TIMEOUT_MS;
    const timer = setTimeout(() => {
      const current = newestSyncedAt(
        queryClient.getQueryData<RepositoryListing>(repositoriesQueryOptions().queryKey)?.items,
      );
      if (waiting.baseline !== null && current === waiting.baseline) {
        setRefreshError(
          "The refresh didn't finish in time. The list below is the last one synced.",
        );
      }
      setWaiting(null);
    }, wait);
    return () => clearTimeout(timer);
  }, [waiting, queryClient]);

  const refreshing =
    refresh.isPending ||
    (waiting !== null && newestSyncedAt(query.data?.items) === waiting.baseline);

  const start = () => {
    setRefreshError(null);
    const baseline = newestSyncedAt(query.data?.items);
    mutate(undefined, {
      onSuccess: () => setWaiting({ baseline }),
      onError: (error) =>
        setRefreshError(
          error instanceof ApiError && error.code === NOT_CONNECTED
            ? "GitHub isn't connected."
            : "The refresh couldn't be started. The list below is the last one synced.",
        ),
    });
  };

  return { query, refreshing, refreshError, refresh: start };
}

export type RepositoryList = ReturnType<typeof useRepositoryList>;

/** Whether the list failed because the workspace has no active installation. */
export function isNotConnected(list: RepositoryList): boolean {
  return list.query.error instanceof ApiError && list.query.error.code === NOT_CONNECTED;
}

/** "Showing the first N of M" when the list was cut at the page cap; nothing otherwise. */
export function TruncationNote({ listing }: { listing: RepositoryListing | undefined }) {
  if (!listing || listing.total <= listing.items.length) return null;
  return (
    <p className="text-xs text-muted-foreground">
      Showing the first {listing.items.length} of {listing.total} repositories.
    </p>
  );
}

function ManageAccessLink() {
  const { data: me } = useQuery(meQueryOptions);
  const isAdmin = can(me?.role, "manage_github_integration");
  const integrations = useQuery({ ...integrationsQueryOptions(), enabled: isAdmin });
  const installation = currentIntegration(integrations.data);
  if (!isAdmin || !installation) return null;
  return (
    <a
      href={manageAccessUrl(installation.installation_id)}
      target="_blank"
      rel="noreferrer noopener"
      className="inline-flex items-center gap-1 text-sm underline-offset-4 hover:underline"
    >
      Manage repository access on GitHub
      <ExternalLink aria-hidden="true" className="size-3" />
      <span className="sr-only">(opens GitHub in a new tab)</span>
    </a>
  );
}

/** Shown in place of the picker when the list can't be used; manual entry stays available. */
export function PickerNotice({ list }: { list: RepositoryList }) {
  const { data: me } = useQuery(meQueryOptions);
  const { query } = list;
  if (query.isPending) return null;
  if (isNotConnected(list)) {
    return (
      <p className="text-sm text-muted-foreground" role="status">
        GitHub isn&apos;t connected, so repositories can&apos;t be listed.{" "}
        {can(me?.role, "manage_github_integration") ? (
          <Link href="/settings/github" className="underline underline-offset-4">
            Connect GitHub in Settings
          </Link>
        ) : (
          "Ask an Admin to connect GitHub in Settings."
        )}{" "}
        Until then, enter the repository below.
      </p>
    );
  }
  if (query.isError && query.data === undefined) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-sm" role="alert">
        <span className="text-destructive">The repository list couldn&apos;t be loaded.</span>
        <Button type="button" variant="outline" size="sm" onClick={() => void query.refetch()}>
          Try again
        </Button>
      </div>
    );
  }
  if (query.data !== undefined && query.data.items.length === 0) {
    return (
      <p className="text-sm text-muted-foreground" role="status">
        No repositories granted: add them on GitHub, then refresh. Until then, enter the repository
        below.
      </p>
    );
  }
  return null;
}

/** The refresh button, its error and the manage-access link. */
export function PickerActions({ list }: { list: RepositoryList }) {
  const connected = !isNotConnected(list);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      {connected ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={list.refreshing}
          onClick={list.refresh}
        >
          {list.refreshing ? (
            <Loader2 aria-hidden="true" className="animate-spin" />
          ) : (
            <RefreshCw aria-hidden="true" />
          )}
          {list.refreshing ? "Refreshing…" : "Refresh"}
        </Button>
      ) : null}
      {connected ? <ManageAccessLink /> : null}
      {list.refreshError ? (
        <p role="alert" className="w-full text-sm text-destructive">
          {list.refreshError}
        </p>
      ) : null}
    </div>
  );
}

/** A searchable list of the synced repositories; archived and already-used ones are disabled. */
export function RepositoryPicker({
  items,
  selectedId,
  onSelect,
}: {
  items: InstallationRepository[];
  selectedId: number | null;
  onSelect: (repo: InstallationRepository) => void;
}) {
  const [search, setSearch] = useState("");
  const shown = items.filter((repo) => matchesRepository(repo, search));
  return (
    <div className="flex flex-col gap-2">
      <Input
        aria-label="Search repositories"
        placeholder="Search repositories"
        autoComplete="off"
        spellCheck={false}
        value={search}
        onChange={(event) => setSearch(event.target.value)}
      />
      {shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">No repository matches the search.</p>
      ) : (
        <ul className="max-h-48 divide-y overflow-y-auto rounded-md border">
          {shown.map((repo) => {
            const reason = unavailableReason(repo);
            const selected = repo.github_repository_id === selectedId;
            return (
              <li key={repo.github_repository_id}>
                <button
                  type="button"
                  disabled={reason !== null}
                  aria-pressed={selected}
                  onClick={() => onSelect(repo)}
                  className="flex w-full flex-wrap items-center gap-2 px-3 py-2 text-left text-sm hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-60 aria-pressed:bg-muted"
                >
                  <span className="font-mono text-xs">{repo.full_name}</span>
                  {repo.private ? <Badge variant="outline">Private</Badge> : null}
                  {reason ? <span className="text-xs text-muted-foreground">{reason}</span> : null}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
