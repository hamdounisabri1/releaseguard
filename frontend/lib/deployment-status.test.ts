import { describe, expect, it } from "vitest";

import {
  DEPLOYMENT_STATUS,
  deploymentPollInterval,
  deploymentStatus,
  isActiveStatus,
} from "@/lib/deployment-status";

describe("deploymentStatus", () => {
  it.each(Object.keys(DEPLOYMENT_STATUS))("has a label and a tone for %s", (status) => {
    const { label, tone } = deploymentStatus(status);
    expect(label).not.toBe("");
    expect(tone).toBeTruthy();
  });

  it.each([
    ["some_new_state", "Some new state"],
    ["constructor", "Constructor"],
    ["", "Unknown"],
  ])("renders the unknown value %j as a neutral %j", (value, label) => {
    expect(deploymentStatus(value)).toEqual({ label, tone: "neutral" });
  });

  it.each(["some_new_state", "constructor"])("doesn't treat %s as active or poll it", (value) => {
    const status = value as Parameters<typeof isActiveStatus>[0];
    expect(isActiveStatus(status)).toBe(false);
    expect(deploymentPollInterval(status)).toBe(false);
  });
});
