import { defineConfig, devices } from "@playwright/test";

/** E2E against the isolated stack of infra/e2e/run.sh (SCRUM-103), which starts and removes it. */
export default defineConfig({
  testDir: "./e2e",
  outputDir: "../test-results/e2e",
  // The tests share one stack and one database, and each waits on the worker.
  workers: 1,
  retries: 0,
  reporter: "list",
  // Generous: the dev server compiles each page on its first hit.
  timeout: 180_000,
  expect: { timeout: 30_000 },
  use: {
    baseURL: "http://localhost:3100",
    actionTimeout: 30_000,
    navigationTimeout: 60_000,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
