import { defineConfig, devices } from "@playwright/test";

// End-to-end tests against a running TickLock (the live site in the 'E2E tests' workflow).
// Accounts come from E2E_ACCOUNTS_FILE (JSON written by the workflow from SSM); never hardcoded.
export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  retries: 1,
  workers: 1, // shared live test accounts: run serially
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report" }], ["json", { outputFile: "test-results/results.json" }]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:5173", trace: "retain-on-failure", screenshot: "only-on-failure",
    // Sandboxed dev machines behind a TLS-inspecting proxy only (never set in CI).
    ...(process.env.E2E_PROXY ? { proxy: { server: process.env.E2E_PROXY }, ignoreHTTPSErrors: true } : {}),
  },
  projects: [
    // Signs each role in once (sign-in is rate-limited per account and per IP) and saves the sessions.
    { name: "setup", testMatch: /auth\.setup\.ts/, use: { ...devices["Desktop Chrome"] } },
    { name: "desktop", use: { ...devices["Desktop Chrome"] }, dependencies: ["setup"], testIgnore: /\.setup\.ts/ },
    { name: "phone", use: { ...devices["Pixel 7"] }, dependencies: ["setup"], testIgnore: [/\.setup\.ts/, /admin\.spec/] },
  ],
});
