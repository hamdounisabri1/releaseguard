"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { DeploymentsTable } from "@/components/deployments/deployments-table";
import { environmentLabel } from "@/components/environments/environment-labels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { DEPLOYMENT_STATUS } from "@/lib/deployment-status";
import { applicationsQueryOptions } from "@/services/applications";
import { type DeploymentFilters, deploymentsQueryOptions } from "@/services/deployments";

const URL_KEYS = ["application_id", "environment_type", "status", "actor", "from", "to", "page"];

const ENVIRONMENT_OPTIONS = (["development", "staging", "production"] as const).map((type) => ({
  value: type,
  label: environmentLabel(type),
}));

const STATUS_OPTIONS = Object.entries(DEPLOYMENT_STATUS).map(([value, { label }]) => ({
  value,
  label,
}));

/** Local midnight `days` after a `yyyy-mm-dd` date, so a day with a clock change stays a day. */
function localMidnight(date: string, days: number): string {
  const [year, month, day] = date.split("-").map(Number);
  return new Date(year, month - 1, day + days).toISOString();
}

export function localDayStart(date: string): string {
  return localMidnight(date, 0);
}

/** The `to` bound is excluded, so it is the start of the next local day. */
export function localDayEnd(date: string): string {
  return localMidnight(date, 1);
}

/** The local day of an ISO instant for a date input, or "" when it isn't one. */
export function toDateInput(iso: string, shiftMs = 0): string {
  const date = new Date(Date.parse(iso) + shiftMs);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

const CONTROL_CLASS =
  "h-8 rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50";

type FilterSelectProps = {
  id: string;
  label: string;
  allLabel: string;
  value: string | undefined;
  options: ReadonlyArray<{ value: string; label: string }>;
  /** Names a value from the URL that isn't one of the options. */
  unknownLabel: string;
  onChange: (value: string | null) => void;
};

function FilterSelect(props: FilterSelectProps) {
  const { id, label, allLabel, value, options, unknownLabel, onChange } = props;
  const known = value === undefined || options.some((option) => option.value === value);
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <select
        id={id}
        className={CONTROL_CLASS}
        value={value ?? ""}
        onChange={(event) => onChange(event.target.value || null)}
      >
        <option value="">{allLabel}</option>
        {known ? null : <option value={value}>{unknownLabel}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
}

type DateFilterProps = {
  id: string;
  label: string;
  value: string;
  onPick: (date: string) => void;
};

/** How long typing must pause before a date applies; leaving the field or Enter applies it at once. */
const DATE_PAUSE_MS = 600;

/**
 * Keeps what is being typed until the field loses focus: a date typed digit by digit passes
 * through other valid dates (day 1 before 15) and years like 0002, which must neither reach the
 * URL nor be replaced by the URL's value.
 */
function DateFilter({ id, label, value, onPick }: DateFilterProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) clearTimeout(timer.current);
    },
    [],
  );

  function apply(date: string) {
    timer.current = null;
    if (date === "" || Number(date.split("-")[0]) >= 1000) onPick(date);
  }

  /** Applies a date that is still waiting for the pause. */
  function applyNow() {
    if (timer.current === null) return;
    clearTimeout(timer.current);
    apply(draft ?? "");
  }

  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        type="date"
        className="w-auto"
        value={draft ?? value}
        onChange={(event) => {
          const next = event.target.value;
          setDraft(next);
          if (timer.current !== null) clearTimeout(timer.current);
          timer.current = setTimeout(() => apply(next), DATE_PAUSE_MS);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter") applyNow();
        }}
        onBlur={() => {
          applyNow();
          setDraft(null);
        }}
      />
    </div>
  );
}

/**
 * Every deployment of the workspace, with filters and the page kept in the URL. A bad URL value
 * is never dropped or corrected: the API refuses it and its 422 is shown under the filters.
 */
export function DeploymentsHistory() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const raw = (key: string) => params.get(key) ?? undefined;
  const filters: DeploymentFilters = {
    applicationId: raw("application_id"),
    environmentType: raw("environment_type"),
    status: raw("status"),
    actor: raw("actor"),
    from: raw("from"),
    to: raw("to"),
    page: raw("page"),
  };
  // The same query as the table's, read here for the pager and the empty state.
  const { data } = useQuery(deploymentsQueryOptions(filters));
  const applications = useQuery(applicationsQueryOptions(true));

  // A push is a transition: `params` stays the old URL until it lands. The next change builds on
  // the latest requested URL, so two quick changes both apply.
  const current = params.toString();
  const requested = useRef(current);
  useEffect(() => {
    requested.current = current;
  }, [current]);

  function go(changes: Record<string, string | null>) {
    const next = new URLSearchParams(requested.current);
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) next.delete(key);
      else next.set(key, value);
    }
    const search = next.toString();
    if (search === requested.current) return;
    requested.current = search;
    router.push(search ? `${pathname}?${search}` : pathname);
  }

  /** A new filter starts again from the first page. */
  function filterBy(key: string, value: string | null) {
    go({ [key]: value, page: null });
  }

  const anyInUrl = URL_KEYS.some((key) => params.has(key));
  const narrowed = URL_KEYS.some((key) => key !== "page" && params.has(key));
  const pastLastPage = data !== undefined && data.total > 0 && data.items.length === 0;
  const lastPage = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const actorName = data?.items.find(
    (item) => item.requested_by === filters.actor,
  )?.requested_by_name;

  function goToPage(page: number) {
    go({ page: page > 1 ? String(page) : null });
  }

  return (
    <>
      <div role="group" aria-label="Deployment filters" className="flex flex-wrap items-end gap-3">
        <FilterSelect
          id="filter-application"
          label="Application"
          allLabel="All applications"
          value={filters.applicationId}
          options={(applications.data?.items ?? []).map((app) => ({
            value: app.id,
            label: app.name,
          }))}
          unknownLabel="Selected application"
          onChange={(value) => filterBy("application_id", value)}
        />
        <FilterSelect
          id="filter-environment"
          label="Environment"
          allLabel="All environments"
          value={filters.environmentType}
          options={ENVIRONMENT_OPTIONS}
          unknownLabel="Unknown environment"
          onChange={(value) => filterBy("environment_type", value)}
        />
        <FilterSelect
          id="filter-status"
          label="Status"
          allLabel="All statuses"
          value={filters.status}
          options={STATUS_OPTIONS}
          unknownLabel="Unknown status"
          onChange={(value) => filterBy("status", value)}
        />
        <DateFilter
          id="filter-from"
          label="From"
          value={toDateInput(filters.from ?? "")}
          onPick={(date) => filterBy("from", date ? localDayStart(date) : null)}
        />
        <DateFilter
          id="filter-to"
          label="To"
          // One millisecond before the excluded bound is the last day shown.
          value={toDateInput(filters.to ?? "", -1)}
          onPick={(date) => filterBy("to", date ? localDayEnd(date) : null)}
        />
        {anyInUrl ? (
          <Button
            variant="outline"
            size="sm"
            onClick={() => go(Object.fromEntries(URL_KEYS.map((key) => [key, null])))}
          >
            Clear filters
          </Button>
        ) : null}
      </div>
      {filters.actor !== undefined ? (
        <p className="flex items-center gap-2 text-sm">
          Requested by {actorName ?? "a selected person"}
          <Button
            variant="ghost"
            size="sm"
            aria-label="Remove requester filter"
            onClick={() => filterBy("actor", null)}
          >
            Remove
          </Button>
        </p>
      ) : null}
      <DeploymentsTable
        filters={filters}
        showApplication
        paged
        onActor={(actorId) => filterBy("actor", actorId)}
        emptyTitle={
          pastLastPage
            ? "No deployments on this page"
            : narrowed
              ? "No matching deployments"
              : "No deployments yet"
        }
        emptyDescription={
          pastLastPage
            ? "This page is past the last deployment."
            : narrowed
              ? "Nothing matches these filters."
              : "Nothing has been deployed yet."
        }
      />
      {data && (data.total > data.page_size || data.page > 1) ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Button
            variant="outline"
            size="sm"
            disabled={data.page <= 1}
            onClick={() => goToPage(Math.min(data.page - 1, lastPage))}
          >
            Previous
          </Button>
          <span>
            Page {data.page} of {lastPage}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={data.page >= lastPage}
            onClick={() => goToPage(data.page + 1)}
          >
            Next
          </Button>
        </div>
      ) : null}
    </>
  );
}
