import { defineConfig } from "@playwright/test";
import path from "node:path";

process.env.PLAYWRIGHT_BROWSERS_PATH ??= path.resolve(
  import.meta.dirname,
  "../../local-data/playwright-browsers",
);
export default defineConfig({
  testDir: "./e2e",
  outputDir: "../../local-data/browser-test-results",
  workers: 1,
  reporter: "list",
  use: {
    channel: process.env.FINSOFT_BROWSER_CHANNEL,
    baseURL: process.env.FINSOFT_TEST_URL ?? "http://127.0.0.1:8770",
    trace: "retain-on-failure",
  },
});
