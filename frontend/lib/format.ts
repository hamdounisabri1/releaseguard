/** For tests only: the app always formats with the browser's locale and time zone. */
type FormatOptions = { locale?: string; timeZone?: string };

/** One cached formatter for the browser's defaults; a new one only when a test asks. */
function formatter(fields: Intl.DateTimeFormatOptions) {
  const local = new Intl.DateTimeFormat(undefined, fields);
  return (iso: string, options?: FormatOptions): string => {
    const format = options
      ? new Intl.DateTimeFormat(options.locale, { ...fields, timeZone: options.timeZone })
      : local;
    return format.format(new Date(iso));
  };
}

/** A UTC timestamp from the API in the user's local time ("27 Nov 2026, 14:05"). */
export const formatDateTime = formatter({ dateStyle: "medium", timeStyle: "short" });

/** Like `formatDateTime` with seconds, for steps that follow each other quickly (a timeline). */
export const formatDateTimeSeconds = formatter({ dateStyle: "medium", timeStyle: "medium" });

/**
 * Like `formatDateTime` with the zone's short name, for deadlines: the hour that a DST change
 * repeats would otherwise read twice. Explicit fields, since `dateStyle` rejects `timeZoneName`.
 */
export const formatDateTimeZone = formatter({
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  timeZoneName: "short",
});
