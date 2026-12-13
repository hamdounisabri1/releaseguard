/** The wizard's five steps, in order, by the slug used in `?step=`. */
export const CONNECT_STEPS = [
  "github",
  "repository",
  "environments",
  "deploy-method",
  "setup-pr",
] as const;

export type ConnectStep = (typeof CONNECT_STEPS)[number];

/** The step index for a `?step=` value; unknown or missing opens the first step. */
export function connectStepIndex(param: string | null): number {
  const index = CONNECT_STEPS.findIndex((slug) => slug === param);
  return index < 0 ? 0 : index;
}

export function connectStepHref(applicationId: string, slug: ConnectStep): string {
  return `/applications/${applicationId}/connect?step=${slug}`;
}
