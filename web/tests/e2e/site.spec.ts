import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { PORT, TEST_ENV } from "../../playwright.e2e.config";
import { site } from "../../src/copy";

// The built client against its own server, which runs with live sessions off.

const ORIGIN = `http://127.0.0.1:${PORT}`;
const SAMPLES = path.resolve(import.meta.dirname, "../../../samples");
// The samples whose data is in place; the portfolio's prices are fetched by a script, so it may be missing.
const TITLES = readdirSync(SAMPLES)
  .filter((id) => readdirSync(path.join(SAMPLES, id)).some((f) => f !== "sample.toml"))
  .map((id) => /^title = "(.*)"$/m.exec(readFileSync(path.join(SAMPLES, id, "sample.toml"), "utf8"))![1])
  .sort();
const FIXTURES = path.resolve(import.meta.dirname, "../fixtures");
const DEPOT_PROMPT = /^prompt = "(.*)"$/m.exec(readFileSync(path.join(SAMPLES, "franchises/sample.toml"), "utf8"))![1];

test.use({ baseURL: ORIGIN });

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Passcode").fill(TEST_ENV.QFIT_PASSCODE);
  await page.getByRole("button", { name: "Open workspace" }).click();
  await page.waitForURL("/");
}

/** Console errors, uncaught exceptions and requests to any other origin, collected while the page runs. */
function watch(page: Page) {
  const errors: string[] = [];
  const foreign: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    const url = new URL(r.url());
    if (url.protocol.startsWith("http") && url.origin !== ORIGIN) foreign.push(r.url());
  });
  return { errors, foreign };
}

test("the home screen lists the samples and a sample fills the composer", async ({ page }) => {
  const seen = watch(page);
  // The test server keeps live sessions off; the page is told they are on so the samples can be chosen. Nothing is
  // sent, so no session starts.
  await page.route("/api/config", (route) => route.fulfill({ json: { live_enabled: true } }));
  await signIn(page);

  await expect(page.getByRole("heading", { level: 1 })).toHaveText(site.HOME_STATEMENT);
  await expect(page.getByRole("region", { name: site.home.samples }).getByRole("listitem")).toHaveCount(TITLES.length);
  for (const title of TITLES) await expect(page.getByRole("button", { name: title })).toBeVisible();

  await page.getByRole("button", { name: TITLES[0] }).click();
  await expect(page.getByLabel("Message")).toHaveValue(DEPOT_PROMPT);
  const attached = page.getByRole("list", { name: "Attach files" });
  await expect(attached.getByRole("listitem")).toHaveCount(1);
  await expect(attached).toContainText("candidate_towns.csv");

  expect(seen.errors).toEqual([]);
  expect(seen.foreign).toEqual([]);
});

test("a finished session opens with its whole history and its record", async ({ page }) => {
  // The depot session as its log stands on disk once finished (deltas are never written), with the quantum run's
  // result file, whose fields the record route reads under the same names.
  const folder = path.join(process.env.QFIT_E2E_RUNS!, "e2edepots001");
  mkdirSync(path.join(folder, "workspace/quantum"), { recursive: true });
  const lines = readFileSync(path.join(FIXTURES, "depots.jsonl"), "utf8").split("\n").filter((l) => l.trim());
  const events = lines.map((l) => JSON.parse(l));
  writeFileSync(path.join(folder, "events.jsonl"), lines.filter((_, i) => events[i].type !== "agent.delta").join("\n") + "\n");
  writeFileSync(path.join(folder, "workspace/quantum/q1.json"), readFileSync(path.join(FIXTURES, "record-depots.json")));
  const request: string = events.find((e) => e.type === "user.message").data.text;
  const answer: string = events.findLast((e) => e.type === "agent.text").data.text;

  const seen = watch(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/s/e2edepots001");

  const conversation = page.getByRole("region", { name: "Conversation" });
  await expect(conversation.getByText(request)).toBeVisible();
  await expect(conversation.getByRole("button", { name: /^4 steps/ })).toBeVisible();
  const card = conversation.getByRole("group", { name: "Quantum run 1" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("Finished");
  await expect(conversation.getByText(answer.slice(0, 80))).toBeVisible();
  const workspace = page.getByRole("region", { name: "Workspace" });
  const record = workspace.getByRole("tab", { name: "Quantum, 1 run" });
  await record.click();
  await expect(record).toHaveAttribute("aria-selected", "true");
  for (const name of ["Atom assignment", "Bitstrings"]) await expect(workspace.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByRole("button", { name: "Continue in a new session" })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveCount(0);

  expect(seen.errors).toEqual([]);
  expect(seen.foreign).toEqual([]);
});
