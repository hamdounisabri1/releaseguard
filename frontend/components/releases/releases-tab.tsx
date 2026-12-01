"use client";

import { useQuery } from "@tanstack/react-query";
import { Package } from "lucide-react";
import Link from "next/link";

import { ReleaseSourceBadge } from "@/components/releases/release-source-badge";
import { ApiErrorState } from "@/components/states/api-error-state";
import { EmptyState } from "@/components/states/empty-state";
import { LoadingState } from "@/components/states/loading-state";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTime } from "@/lib/format";
import { applicationReleasesQueryOptions, shortSha } from "@/services/releases";

/** The application's releases, newest first, each linking to its details. */
export function ReleasesTab({ applicationId }: { applicationId: string }) {
  const query = useQuery(applicationReleasesQueryOptions(applicationId));
  if (query.isPending) return <LoadingState label="Loading releases…" />;
  // A failed background refetch keeps the loaded data on screen (frontend.md).
  if (query.data === undefined) {
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  if (query.data.items.length === 0) {
    return (
      <EmptyState
        icon={Package}
        title="No releases yet"
        description="A release appears here when the CI workflow registers a build, or when an Admin or Developer registers one by hand."
      />
    );
  }
  return (
    <>
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Version</TableHead>
              <TableHead className="hidden sm:table-cell">Commit</TableHead>
              <TableHead className="hidden md:table-cell">Digest</TableHead>
              <TableHead>Source</TableHead>
              <TableHead className="hidden md:table-cell">Registered</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.items.map((release) => (
              <TableRow key={release.id}>
                <TableCell>
                  <Link
                    href={`/releases/${release.id}`}
                    className="font-medium underline-offset-4 hover:underline"
                  >
                    {release.version}
                  </Link>
                  {release.branch ? (
                    <p className="font-mono text-xs text-muted-foreground">{release.branch}</p>
                  ) : null}
                </TableCell>
                <TableCell className="hidden font-mono text-xs sm:table-cell">
                  {shortSha(release.commit_sha)}
                </TableCell>
                <TableCell className="hidden font-mono text-xs md:table-cell">
                  sha256:{shortSha(release.image_digest)}…
                </TableCell>
                <TableCell>
                  <ReleaseSourceBadge source={release.source} />
                </TableCell>
                <TableCell className="hidden text-muted-foreground md:table-cell">
                  <time dateTime={release.created_at}>{formatDateTime(release.created_at)}</time>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {query.data.total > query.data.items.length ? (
        <p className="text-sm text-muted-foreground">
          Showing the newest {query.data.items.length} of {query.data.total} releases.
        </p>
      ) : null}
    </>
  );
}
