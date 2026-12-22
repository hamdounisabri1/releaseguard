/**
 * Text for a value the API may add before this build knows it: "some_state" reads "Some state".
 * The neutral fallback of every status and code map, so nothing renders blank or claims too much.
 */
export function readableValue(value: string): string {
  const text = value.replaceAll("_", " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "Unknown";
}

/** The label of `value` in `labels`, else `value` made readable. Own keys only ("constructor"). */
export function labelFor(labels: Readonly<Record<string, string>>, value: string): string {
  return Object.hasOwn(labels, value) ? labels[value] : readableValue(value);
}
