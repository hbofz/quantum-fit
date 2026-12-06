import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

// The built client served by the app itself, as in production; run `npm run build` first. It starts its own server on
// a port of its own (QFIT_E2E_PORT, or 8475), never reusing a running one, with a test passcode and secret, live
// sessions off, the own-key door off, and its sessions in a fresh temporary folder, whatever ~/.config/qfit/env
// says.
export const PORT = Number(process.env.QFIT_E2E_PORT || 8475);
const root = path.resolve(import.meta.dirname, "..");
// Made once in the main process; workers inherit the path, so a test can write a finished session into it before the
// page asks for it.
process.env.QFIT_E2E_RUNS ??= mkdtempSync(path.join(tmpdir(), "qfit-e2e-"));

export const TEST_ENV = {
  QFIT_PASSCODE: "test-passcode-0123456789",
  QFIT_SECRET: "0".repeat(64),
  QFIT_LIVE: "off",
};

export default defineConfig({
  testDir: "tests/e2e",
  workers: 2,
  fullyParallel: true,
  reporter: [["list"]],
  use: { baseURL: `http://127.0.0.1:${PORT}`, reducedMotion: "reduce" },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] },
      },
    },
  ],
  webServer: {
    command: `uv run qfit web serve --port ${PORT}`,
    cwd: root,
    url: `http://127.0.0.1:${PORT}/healthz`,
    reuseExistingServer: false,
    env: {
      ...TEST_ENV,
      QFIT_MAX_JOBS: "0",
      QFIT_KEY_CODE: "",
      QFIT_RUNS: process.env.QFIT_E2E_RUNS,
    },
  },
});
