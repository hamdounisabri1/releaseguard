import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { mainNav } from "@/lib/navigation";

const appDir = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "app", "(app)");

describe("sidebar navigation", () => {
  // The literal file: the catch-all `[...slug]` would answer any link with a 404 page.
  it.each(mainNav.map((item) => item.href))("has a page for %s", (href) => {
    expect(existsSync(path.join(appDir, href, "page.tsx"))).toBe(true);
  });
});
