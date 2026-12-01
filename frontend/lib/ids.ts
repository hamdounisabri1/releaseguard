const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Whether a route param can name a resource at all; anything else is "not found" at once
 * (the API would answer 422 for a malformed id, which isn't what the user needs to see). */
export function isUuid(value: string | undefined): value is string {
  return value !== undefined && UUID.test(value);
}
