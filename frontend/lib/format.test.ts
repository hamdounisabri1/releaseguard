import { describe, expect, it } from "vitest";

import { formatDateTime, formatDateTimeSeconds, formatDateTimeZone } from "./format";

// Locale and zone are always given: the result must not depend on the machine running the test.
const paris = { locale: "en-GB", timeZone: "Europe/Paris" };
const newYork = { locale: "en-GB", timeZone: "America/New_York" };

describe("formatting a UTC timestamp in the user's zone", () => {
  it("moves to the next day and year just before UTC midnight", () => {
    const text = formatDateTime("2026-12-31T23:30:00Z", paris);

    expect(text).toContain("1 Jan 2027");
    expect(text).toContain("00:30");
  });

  it("shows an expiry at UTC midnight on the previous day west of Greenwich", () => {
    const text = formatDateTimeZone("2026-12-23T00:00:00Z", newYork);

    expect(text).toContain("22 Dec 2026");
    expect(text).toContain("19:00");
  });

  it.each([
    ["2026-03-29T00:59:59Z", "01:59:59"],
    ["2026-03-29T01:00:00Z", "03:00:00"],
    ["2026-10-25T00:59:59Z", "02:59:59"],
    ["2026-10-25T01:00:00Z", "02:00:00"],
  ])("follows the clock change: %s is %s in Paris", (iso, clock) => {
    expect(formatDateTimeSeconds(iso, paris)).toContain(clock);
  });

  it("tells the two 02:30s of the autumn change apart by their zone", () => {
    const summer = "2026-10-25T00:30:00Z";
    const winter = "2026-10-25T01:30:00Z";

    expect(formatDateTime(summer, paris)).toBe(formatDateTime(winter, paris));
    expect(formatDateTimeZone(summer, paris)).toContain("02:30");
    expect(formatDateTimeZone(winter, paris)).toContain("02:30");
    expect(formatDateTimeZone(summer, paris)).not.toBe(formatDateTimeZone(winter, paris));
  });

  it("reads an offset other than Z as the same instant", () => {
    expect(formatDateTimeZone("2026-12-22T19:00:00-05:00", paris)).toBe(
      formatDateTimeZone("2026-12-23T00:00:00Z", paris),
    );
  });
});
