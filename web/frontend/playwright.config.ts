import { defineConfig } from "@playwright/test";

// Runs against the demo stack (compose.yaml + compose.demo.yaml). See docs/guide.md, "Demo and tests".
export default defineConfig({
  testDir: "e2e", timeout: 120_000, workers: 1, reporter: "line",
  use: { baseURL: process.env.BASE_URL ?? "http://127.0.0.1:8090", viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2, launchOptions: process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {} },
});
