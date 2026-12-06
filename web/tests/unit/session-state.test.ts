import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import * as copy from "../../src/copy";
import { applyCut } from "./cuts";
import { sampleSummary } from "../../src/session/Home";
import { OutputPane } from "../../src/session/OutputPane";
import { initialSession, reduceEvents, reduceSession } from "../../src/session/reduce";
import {
  selectConversation,
  selectComposer,
  selectJobCard,
  selectOutputs,
  selectPlan,
  selectStatus,
  selectSteps,
  verdictShape,
} from "../../src/session/select";
import type { SessionState } from "../../src/session/types";
import type { WireEvent } from "../../src/state/types";

type Raw = Omit<WireEvent, "seq">;

const raw: Raw[] = readFileSync(new URL("../fixtures/portfolio.jsonl", import.meta.url), "utf8")
  .split("\n")
  .filter((line) => line.trim())
  .map((line) => JSON.parse(line));
const events: WireEvent[] = raw.map((e, i) => ({ ...e, seq: i }));
const full = reduceEvents(events);
const END = events.at(-1)!.at;

const CHART = "Risk and return by holding";
const ORDER = [
  CHART,
  "Proposed holdings",
  "Where the companies are based",
  "Portfolio recommendation",
  "Board summary",
  "Efficient frontier",
  "Holdings correlation network",
];

/** Events written by hand, numbered from 0. */
const seqd = (list: Raw[]): WireEvent[] => list.map((e, i) => ({ ...e, seq: i }));
const ev = (type: string, data: any, agent = "orchestrator", at = 100): Raw => ({ type, at, agent, data });

function freeze<T>(x: T): T {
  if (x && typeof x === "object" && !Object.isFrozen(x)) {
    Object.freeze(x);
    for (const v of Object.values(x)) freeze(v);
  }
  return x;
}

test("outputs keep order and versions", () => {
  expect(full.order).toEqual(ORDER);
  const chart = full.outputs[CHART];
  expect(chart.type).toBe("chart");
  expect(chart.versions.map((v) => v.version)).toEqual([1, 2]);
  expect(chart.versions[1].url).toBe("/tests/fixtures/chart-v2.vl.json");
  expect(chart.versions[1].downloadUrl).toBe("/tests/fixtures/chart-v2.vl.json");
  expect(chart.versions[0].format).toBe("vega-lite");
  expect(full.outputs["Board summary"].versions[0].previews?.pages).toHaveLength(3);
  expect(full.outputs["Efficient frontier"].versions[0].previews).toBeNull();
});

test("the version label and change note", () => {
  expect(copy.site.workspace.versionOf(2, 2)).toBe("Version 2 of 2");
  const chart = full.outputs[CHART];
  expect(chart.versions[1].change).toBe("Marks the seven holdings kept and greys out the three left out.");
  expect(chart.versions[0].change).toBe("");
});

test("a version without a change note shows no line", () => {
  // as a session recorded before change notes existed
  const published = raw
    .filter((e) => e.type === "output" && e.data.title === CHART)
    .map((e, i) => {
      const { change: _, ...data } = e.data;
      return { ...e, seq: i, data };
    });
  const output = reduceEvents(published).outputs[CHART];
  expect(output.versions.map((v) => v.change)).toEqual(["", ""]);
  const html = renderToStaticMarkup(createElement(OutputPane, { output, version: output.versions[1], onVersion: () => {} }));
  expect(html).toContain("Version 2 of 2");
  expect(html).not.toContain("New in version");
});

test("each output is one card in the conversation, at its latest version", () => {
  const items = selectConversation(full, END, {});
  const asks = items.flatMap((i) => (i.kind === "user" ? [i] : []));
  expect(asks).toHaveLength(1);
  expect(asks[0].files).toEqual(["prices_2021_2025.csv", "holdings.xlsx"]);
  const cards = items.flatMap((i) => (i.kind === "output" ? [i] : []));
  expect(cards).toHaveLength(full.order.length);
  expect(cards.filter((c) => c.title === CHART)).toEqual([
    { kind: "output", key: `o:${CHART}`, title: CHART, type: "chart", url: "/tests/fixtures/chart-v2.vl.json", kindLabel: "Chart, version 2" },
  ]);
  expect(cards.find((c) => c.title === "Proposed holdings")?.kindLabel).toBe("Table");
  expect(copy.site.outputLine("chart", "Cost by depot set", 2)).toBe("Chart: Cost by depot set, version 2");
});

test("steps cover every agent", () => {
  expect(new Set(full.steps.map((st) => st.agent))).toEqual(new Set(["orchestrator", "verifier"]));
  const group = selectConversation(full, END, {}).find((i) => i.kind === "steps" && i.verifier);
  expect(group?.kind === "steps" && group.rows.map((r) => [r.label, r.verifier])).toEqual([["Read q1.json", true]]);
  expect(group?.kind === "steps" && group.finished).toBe(true);
  const verifier = selectSteps(full).filter((st) => full.steps.find((x) => x.id === st.id)?.agent === "verifier");
  expect(verifier).toHaveLength(1);
  expect(verifier[0]).toMatchObject({ label: "Read q1.json", status: "done", read: ["/workspace/quantum/q1.json"], wrote: [] });
  const write = selectSteps(full).find((st) => st.label === "Wrote problem.json");
  expect(write).toMatchObject({ read: [], wrote: ["/workspace/work/problem.json"] });
  // the plan's own updates are not steps the person reads
  expect(selectSteps(full).some((st) => full.steps.find((x) => x.id === st.id)?.name === "todo_write")).toBe(false);
});

test("a republished output's step says its version", () => {
  const labels = selectSteps(full).map((st) => st.label);
  expect(labels).toContain("Published Risk and return by holding");
  expect(labels).toContain("Published Risk and return by holding, version 2");
});

test("each quantum step shows its own run", () => {
  // a second run after the first, started and checked
  const second: Raw[] = [
    ev("tool.started", { name: "run_quantum", input: { problem_path: "/workspace/work/problem2.json" } }, "orchestrator", 2e9),
    ev("quantum.job", { job_id: "q2", state: "running", backend: "cloud", emulator: "EMU_MPS", atoms: 12, shots: 300, expected_s: [60, 600] }, "orchestrator", 2e9 + 1),
    ev("tool.finished", { name: "run_quantum", is_error: false, text: '{"job_id": "q2"}' }, "orchestrator", 2e9 + 1),
    ev("tool.started", { name: "quantum_status", input: { job_id: "q1" } }, "orchestrator", 2e9 + 2),
  ];
  const s = reduceEvents(second.map((e, i) => ({ ...e, seq: events.length + i })), full);
  const runs = selectSteps(s).filter((st) => st.name === "run_quantum" || st.name === "quantum_status");
  expect(runs.map((st) => st.jobId)).toEqual(["q1", "q1", "q2", "q1"]);
  // a start whose result has not come back takes the run reported after it began
  const pending = reduceEvents(second.slice(0, 2).map((e, i) => ({ ...e, seq: events.length + i })), full);
  expect(selectSteps(pending).findLast((st) => st.name === "run_quantum")?.jobId).toBe("q2");
});

test("todos drive the plan", () => {
  const plan = selectPlan(full);
  // the agent has answered, so the step it left in progress is paused, not current
  expect(full.status).not.toBe("working");
  expect(plan.map((p) => p.status)).toEqual(["done", "done", "done", "paused", "planned"]);
  const working = reduceEvents(events.slice(0, events.findIndex((e) => e.type === "session.finished")));
  expect(selectPlan(working).filter((p) => p.status === "current")).toHaveLength(1);
  expect(plan[0].label).toBe("Profile the price history");
  // the -ing form only while the agent works on it
  expect(plan[3].label).toBe("Check the result with the verifier");
  expect(full.todos).toHaveLength(5);
});

test("the job card has words and no percentage", () => {
  const card = selectJobCard(full.jobs.q1, END);
  expect(card).toMatchObject({
    backend: "Exact emulation on this server",
    state: copy.site.jobStates.done,
    expected: "Usually 3 s to 2 min",
    statements: [full.jobs.q1.facts!.statements[0]],
  });
  expect(card.elapsed).toBe("15 s");
  expect(JSON.stringify(card)).not.toContain("%");
  expect(full.jobs.q1).toMatchObject({ state: "done", backend: "local", atoms: 10, shots: 500, weightsUsed: true, expectedS: [3, 90] });
  expect(full.jobs.q1.result).toBeDefined();
  expect(copy.site.expected(2, 60)).toBe("Usually 2 s to 1 min");

  // a running job's time counts on from its last report
  const running = reduceEvents(events.filter((e) => e.type !== "quantum.job" || e.data.state !== "done"));
  const job = running.jobs.q1;
  expect(job.state).toBe("running");
  const live = selectJobCard(job, job.updatedAt + 30);
  expect(live.elapsed).toBe("31 s");
  expect(live.state).toBe(copy.site.jobStates.running);
  expect(JSON.stringify(live)).not.toContain("%");
});

test("the job card names the engine", () => {
  const labels: Record<string, string> = {
    "emu-sv": "Pasqal emu-sv on this server",
    "emu-mps": "Pasqal emu-mps on this server, approximate",
    "QuTiP exact": "Exact emulation on this server",
    EMU_MPS: "Pasqal cloud emulator (EMU_MPS)",
    EMU_FUTURE: "EMU_FUTURE",
  };
  for (const [e, label] of Object.entries(labels)) expect(selectJobCard({ ...full.jobs.q1, emulator: e }, END).backend).toBe(label);
});

test("the job card stages", () => {
  const depots: Raw[] = readFileSync(new URL("../fixtures/depots.jsonl", import.meta.url), "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line));
  const s = reduceEvents(depots.map((e, i) => ({ ...e, seq: i })));
  const job = s.jobs.q1;
  const card = (patch: Partial<typeof job>) => selectJobCard({ ...job, ...patch }, job.updatedAt);
  expect(job.ran).toBe(true);
  expect(card({ state: "queued", ran: false })).toMatchObject({ id: "q1", stage: 1, live: true, failed: false });
  expect(card({ state: "running" })).toMatchObject({ stage: 2, live: true });
  expect(card({ state: "done" })).toMatchObject({ stage: 3, live: false, replayed: false, hasRecord: false });
  expect(card({ state: "failed", ran: true })).toMatchObject({ stage: 2, failed: true, live: false });
  expect(card({ state: "failed", ran: false })).toMatchObject({ stage: 1, failed: true });
  expect(card({}).stages).toEqual(["Prepared", "Queued", "Running", "Results"]);
  expect(card({}).line).toBe("12 atoms, 500 readings, usually\u00a05\u00a0s\u00a0to\u00a01\u00a0min");
  expect(card({ state: "done", replayed: true })).toMatchObject({ state: copy.site.jobStates.replayed, replayed: true });
  expect(selectJobCard(job, job.updatedAt, true).hasRecord).toBe(true);
  const items = (records: Record<string, unknown>) => selectConversation(s, job.updatedAt, records).filter((i) => i.kind === "job");
  expect(items({ q1: {} })).toMatchObject([{ kind: "job", job: { hasRecord: true } }]);
  expect(items({})).toMatchObject([{ kind: "job", job: { hasRecord: false } }]);
});

test("the job card says when a run waits or runs long", () => {
  const base = { job_id: "q1", backend: "local", emulator: "emu-sv", atoms: 12, shots: 500, expected_s: [5, 60] };
  const job = (log: Raw[]) => reduceEvents(log.map((e, i) => ({ ...e, seq: i }))).jobs.q1;
  const state = (log: Raw[], now: number) => selectJobCard(job(log), now).state;
  const t = copy.site.jobStates;

  const queued = ev("quantum.job", { ...base, state: "queued", waiting: false }, "orchestrator", 90);
  const waiting = ev("quantum.job", { ...base, state: "queued", waiting: true }, "orchestrator", 95);
  const running = ev("quantum.job", { ...base, state: "running", waiting: false }, "orchestrator", 100);
  const again = ev("quantum.job", { ...base, state: "running", waiting: false, elapsed_s: 30 }, "orchestrator", 140);
  const done = ev("quantum.job", { ...base, state: "done", waiting: false }, "orchestrator", 170);

  expect(state([queued], 95)).toBe(t.queued);
  expect(state([queued, waiting], 96)).toBe(t.waiting);
  expect(state([queued, waiting], 1000)).toBe(t.waiting);
  expect(state([queued], 1000)).toBe(t.queued);
  const log = [queued, waiting, running, again];
  expect(job(log)).toMatchObject({ waiting: false, runningAt: 100 });
  expect(state(log, 150)).toBe(t.running);
  expect(state(log, 161)).toBe(t.slow);
  expect(state([...log, done], 1000)).toBe(t.done);
  const replayed = ev("quantum.job", { ...base, state: "done", replayed: true }, "orchestrator", 1);
  expect(state([ev("quantum.job", { ...base, state: "queued" }, "orchestrator", 0), replayed], 1000)).toBe(t.replayed);
  // a reload reduces the same log again and reads the same states
  expect(state(log, 161)).toBe(state([...log], 161));
  expect(job(log)).toEqual(job([...log]));
  // an older log without the waiting field
  expect(job([ev("quantum.job", { ...base, state: "queued" })]).waiting).toBe(false);
});

test("a run that never started reads Did not start with hollow atoms", () => {
  const base = { job_id: "q1", backend: "local", emulator: "emu-sv", atoms: 12, shots: 500, expected_s: [5, 60] };
  const log = [ev("quantum.job", { ...base, state: "queued" }, "orchestrator", 90), ev("quantum.job", { ...base, state: "failed", error: "No room." }, "orchestrator", 95)];
  const job = reduceEvents(log.map((e, i) => ({ ...e, seq: i }))).jobs.q1;
  expect(job.runningAt).toBeUndefined();
  expect(selectJobCard(job, 100)).toMatchObject({ state: "Did not start", look: "failed", failed: true });
});

test("fit verdict is selected with its label", () => {
  expect(full.fit).toMatchObject({ verdict: "partly_fits", reasons: expect.any(Array) });
  expect(copy.site.fitLabels).toEqual({
    fits: "Fits Pasqal’s machines",
    partly_fits: "Partly fits Pasqal’s machines",
    does_not_fit: "Does not fit; solved classically",
  });
  expect(selectConversation(initialSession, 0, {})).toEqual([]);
});

test("tool.finished closes the right step", () => {
  const list = seqd([
    ev("user.message", { text: "Go", files: [] }),
    ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }),
    ev("tool.started", { name: "read", input: { file_path: "/workspace/a.json" } }, "verifier", 101),
    ev("tool.started", { name: "read", input: { file_path: "/workspace/b.json" } }, "orchestrator", 102),
    ev("tool.finished", { name: "read", is_error: false, text: "b" }, "orchestrator", 103),
  ]);
  const s = reduceEvents(list);
  expect(s.steps.map((st) => [st.agent, st.finishedAt, st.text])).toEqual([
    ["verifier", undefined, undefined],
    ["orchestrator", 103, "b"],
  ]);
  const group = s.turns[0].items.find((i) => i.kind === "group");
  expect(group?.kind === "group" && group.steps[0].finishedAt).toBeUndefined();

  const t = reduceSession(s, { ...ev("tool.finished", { name: "read", is_error: true, text: "a" }, "verifier", 104), seq: 5 });
  expect(t.steps[0]).toMatchObject({ finishedAt: 104, text: "a", isError: true, id: 2 });
  const g = t.turns[0].items.find((i) => i.kind === "group");
  expect(g?.kind === "group" && g.steps[0]).toMatchObject({ finishedAt: 104, text: "a", isError: true });
  expect(selectSteps(t)[0].status).toBe("failed");
});

test("old events are ignored", () => {
  expect(reduceSession(full, events[5])).toBe(full);
  expect(reduceSession(full, events.at(-1)!)).toBe(full);
  expect(full.lastSeq).toBe(events.length - 1);
});

test("reducing never changes the old state", () => {
  let s: SessionState = freeze(structuredClone(initialSession));
  for (const e of events) s = freeze(reduceSession(s, e));
  expect(s).toEqual(full);
});

test("unseen outputs", () => {
  const seen = { [CHART]: 1, "Proposed holdings": 1 };
  const outputs = selectOutputs(full, seen);
  expect(outputs.map((o) => o.title)).toEqual(ORDER);
  expect(outputs[0]).toMatchObject({ type: "chart", unseen: true, latest: { version: 2 } });
  expect(outputs[0].versions).toHaveLength(2);
  expect(outputs[1].unseen).toBe(false);
  expect(outputs[2].unseen).toBe(true);
  expect(selectOutputs(full, { [CHART]: 2 })[0].unseen).toBe(false);
});

test("step labels", () => {
  const label = copy.site.stepLabel;
  expect(label("bash", { command: "python x.py", description: "Profile the price history" })).toBe("Profile the price history");
  expect(label("bash", {})).toBe("Ran a command");
  // without a description, the command in a few words
  expect(label("bash", { command: "python x.py" })).toBe("Ran x.py");
  expect(label("bash", { command: "cd /workspace/work && python score.py | tail -3" })).toBe("Ran score.py");
  expect(label("bash", { command: "mkdir -p /workspace/work && cd /workspace/work && cat > prep.py <<'EOF'\nimport pandas" })).toBe("Wrote prep.py");
  expect(label("bash", { command: "cd /workspace/work && python - <<'EOF'\nimport re" })).toBe("Ran a Python snippet");
  expect(label("bash", { command: 'cd /workspace/work; python3 -I -c "\nimport csv"' })).toBe("Ran a Python snippet");
  expect(label("bash", { command: "cat /workspace/inputs/candidate_towns.csv; ls /workspace/reference" })).toBe("Ran cat candidate_towns.csv; ls reference");
  expect(label("bash", { command: "cd /workspace; ls -la inputs work outputs quantum reference 2>&1; cat inputs/candidate_towns.csv" })).toBe(
    "Ran ls -la inputs work outputs quantum reference\u2026",
  );
  expect(label("read", { file_path: "/workspace/inputs/holdings.xlsx" })).toBe("Read holdings.xlsx");
  expect(label("write", { file_path: "/workspace/work/problem.json", content: "" })).toBe("Wrote problem.json");
  expect(label("edit", { file_path: "work/solve.py" })).toBe("Edited solve.py");
  expect(label("glob", { pattern: "*.csv" })).toBe("Searched the files");
  expect(label("grep", { pattern: "ticker" })).toBe("Searched the files");
  expect(label("publish", { title: "Board summary" })).toBe("Published Board summary");
  expect(label("record_fit", {})).toBe("Recorded whether Pasqal’s machines fit");
  expect(label("run_quantum", {})).toBe("Started a quantum run");
  expect(label("quantum_status", { job_id: "q1" })).toBe("Checked the quantum run");
  expect(label("todo_write", { todos: [] })).toBe("");
});

test("status words", () => {
  const words = copy.site.status;
  expect(words).toEqual({
    connecting: "Connecting",
    running: "Working",
    ready: "Ready for your next message",
    reconnecting: "Reconnecting",
    ended: "Session ended",
    lost: "Connection lost",
    failed: "Stopped after an error",
    quantum: expect.any(Function),
  });
  expect(words.quantum("2", "Running", "8 s")).toBe("Running quantum run 2, 8 s");
  expect(words.quantum("2", "Waiting for another session’s quantum run", "8 s")).toBe("Quantum run 2, waiting for another session’s quantum run");
  expect(copy.site.RETRY).toBe("Retry");
  const working = reduceEvents(events.slice(0, 10));
  expect(selectStatus(initialSession, "open", 0)).toEqual({ word: words.connecting, retry: false, dot: "idle" });
  expect(selectStatus(working, "open", 0)).toEqual({ word: words.running, retry: false, dot: "working" });
  expect(selectStatus(working, "reconnecting", 0)).toEqual({ word: words.reconnecting, retry: false, dot: "working" });
  expect(selectStatus(working, "closed", 0)).toEqual({ word: words.lost, retry: true, dot: "ended" });
  expect(selectStatus(full, "open", END)).toEqual({ word: words.ready, retry: false, dot: "idle" });

  const closed = reduceSession(full, { ...ev("session.closed", { reason: "idle" }), seq: events.length });
  expect(selectStatus(closed, "closed", END)).toEqual({ word: words.ended, retry: false, dot: "ended" });

  // the spending limit ends the session; it is not an error
  const spent = reduceSession(working, { ...ev("session.error", { subtype: "error_max_budget_usd", errors: [] }), seq: 10 });
  expect(selectStatus(spent, "open", 0)).toEqual({ word: words.ended, retry: false, dot: "ended" });
  expect(selectStatus(spent, "closed", 0)).toEqual({ word: words.ended, retry: false, dot: "ended" });
  expect(selectSteps(spent).some((st) => st.status === "running")).toBe(false);
  expect(selectConversation(spent, 0, {}).at(-1)).toMatchObject({ kind: "notice", tone: "ink", ...copy.site.notice.budget });

  const failed = reduceSession(working, { ...ev("session.error", { subtype: "server_error", errors: [] }), seq: 10 });
  expect(selectStatus(failed, "open", 0)).toEqual({ word: words.failed, retry: true, dot: "error" });
  expect(selectStatus(failed, "closed", 0)).toEqual({ word: words.failed, retry: true, dot: "error" });

  expect(selectComposer(working).disabled).toBe(copy.site.WORKING);
  expect(selectComposer(full).disabled).toBeUndefined();
  expect(selectComposer(closed).disabled).toBe(copy.site.endedSentence("idle"));

  // a run still going when the session stops did not finish, and the plan no longer says it is under way
  const stopped = reduceEvents([...events.slice(0, events.findIndex((e) => e.type === "quantum.job") + 1), { ...ev("session.closed", { reason: "idle" }), seq: 999 }]);
  expect(Object.values(stopped.jobs)[0].state).toBe("failed");
  expect(selectPlan(stopped).some((p) => p.status === "current")).toBe(false);
  expect(selectPlan(stopped).find((p) => p.status === "paused")?.label).toBe("Run the selection on the quantum emulator");

  // an error before any message is still a failure, with Retry
  const early = reduceSession(reduceEvents(events.slice(0, 1)), { ...ev("session.error", { message: "boom" }), seq: 1 });
  expect(selectStatus(early, "closed", 0)).toEqual({ word: words.failed, retry: true, dot: "error" });
});

test("the status dot follows what runs", () => {
  const depots: Raw[] = readFileSync(new URL("../fixtures/depots.jsonl", import.meta.url), "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line));
  const at = (cut: string) => reduceEvents(seqd(applyCut(depots, cut)));
  const then = (s: SessionState, ...list: Raw[]) => reduceEvents(list.map((e, i) => ({ ...e, seq: s.lastSeq + 1 + i })), s);
  const status = (s: SessionState, connection: "open" | "closed" = "open") => selectStatus(s, connection, s.jobs.q1?.updatedAt ?? 100);

  const asked = at("asked");
  expect(status(asked).dot).toBe("working");
  const running = at("job-running");
  expect(status(running).dot).toBe("quantum");
  expect(status(running).word).toMatch(/^Running quantum run 1, /);
  // a stop leaves the submitted run going, so the dot keeps its colour
  expect(status(then(running, ev("session.finished", { stopped: true }))).dot).toBe("quantum");
  expect(status(at("job-queued")).word).toBe("Quantum run 1, waiting in the queue");
  expect(status(at("all"))).toMatchObject({ dot: "idle", word: copy.site.status.ready });
  expect(status(then(asked, ev("session.error", { subtype: "server_error" }, "web"))).dot).toBe("error");
  expect(status(then(asked, ev("session.error", { subtype: "error_max_budget_usd" }, "web")))).toEqual({ word: copy.site.status.ended, retry: false, dot: "ended" });
  expect(status(then(asked, ev("session.closed", { reason: "idle" }, "web")), "closed").dot).toBe("ended");
});

test("one verdict shape per verdict", () => {
  expect(verdictShape("fits")).toBe("filled");
  expect(verdictShape("partly_fits")).toBe("half");
  expect(verdictShape("does_not_fit")).toBe("hollow");
});

test("step output is kept whole", () => {
  const started = events.find((e) => e.type === "tool.started" && e.data.name === "bash")!;
  const finished = events.find((e) => e.type === "tool.finished" && e.data.name === "bash")!;
  const step = selectSteps(full).find((st) => st.id === started.seq)!;
  expect(step.label).toBe("Profile the price history");
  expect(step.status).toBe("done");
  // the back end sends bash's result as {output, exit_code, timed_out}; the step shows the output itself
  expect(step.output).toBe(JSON.parse(finished.data.text).output);
  expect(step.output!.trimEnd().split("\n")).toHaveLength(120);
  expect(step.input).toEqual(started.data.input);
  expect(step.duration).toBe("6 s");
});

test("the session's start, cost and budget are kept", () => {
  expect(full.meta).toEqual({ at: events[0].at, budgetUsd: 6, continuedFrom: null });
  expect(full.cost).toEqual({ usd: 2.37, turns: 31 });
  expect(full.status).toBe("idle");
});

test("parallel calls by one agent close in the order they went out", () => {
  const s = reduceEvents(
    seqd([
      ev("user.message", { text: "Go", files: [] }),
      ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }),
      ev("tool.started", { name: "read", input: { file_path: "/workspace/a.csv" } }, "verifier", 101),
      ev("tool.started", { name: "read", input: { file_path: "/workspace/b.csv" } }, "verifier", 102),
      ev("tool.finished", { name: "read", is_error: false, text: "a" }, "verifier", 103),
      ev("tool.finished", { name: "read", is_error: false, text: "b" }, "verifier", 105),
    ]),
  );
  expect(selectSteps(s).map((st) => [st.label, st.output, st.duration])).toEqual([
    ["Read a.csv", "a", "2\u00a0s"],
    ["Read b.csv", "b", "3\u00a0s"],
  ]);
  const group = s.turns[0].items.find((i) => i.kind === "group");
  expect(group?.kind === "group" && group.steps.map((st) => st.text)).toEqual(["a", "b"]);
});

test("a command that fails or runs out of time is a failed step", () => {
  const bash = (k: number, result: object) => [
    ev("tool.started", { name: "bash", input: { command: "python x.py" } }, "orchestrator", 100 + k),
    ev("tool.finished", { name: "bash", is_error: false, text: JSON.stringify(result) }, "orchestrator", 101 + k),
  ];
  const s = reduceEvents(
    seqd([
      ev("user.message", { text: "Go", files: [] }),
      ...bash(0, { output: "Traceback\n", exit_code: 1, timed_out: false }),
      ...bash(2, { output: "", exit_code: -1, timed_out: true, note: "The command was stopped after 120 seconds." }),
      ...bash(4, { job_id: "j1", log: "/workspace/.jobs/j1.log", note: "Running in the background." }),
    ]),
  );
  expect(selectSteps(s).map((st) => [st.status, st.output])).toEqual([
    ["failed", "Traceback\n"],
    ["failed", ""],
    ["done", JSON.stringify({ job_id: "j1", log: "/workspace/.jobs/j1.log", note: "Running in the background." })],
  ]);
});

test("a malformed todo list leaves the plan as it was", () => {
  const todo = { content: "Read the data", status: "in_progress", activeForm: "Reading the data" };
  const s = reduceEvents(
    seqd([
      ev("user.message", { text: "Go", files: [] }),
      ev("tool.started", { name: "todo_write", input: { todos: [todo] } }),
      ev("tool.started", { name: "todo_write", input: { todos: [null, { content: "x", status: "doing", activeForm: "x" }] } }),
    ]),
  );
  expect(s.todos).toEqual([todo]);
});

test("the site never points to a recorded run", () => {
  for (const reason of ["api_error", "idle", "server restarted", "error_max_budget_usd", undefined])
    expect(copy.site.endedSentence(reason)).not.toMatch(/recorded run/);
  expect(copy.site.endedSentence("idle")).toBe("This session closed after a long time without activity.");
});

test("a sample card shows whole sentences, never an ellipsis after a full stop", () => {
  const depots =
    "We distribute building supplies across the English Midlands and want to open depots in some of these twelve towns. Two depots closer than 40 km would compete for the same customers. Which towns should we choose?";
  expect(sampleSummary(depots)).toBe("We distribute building supplies across the English Midlands and want to open depots in some of these twelve towns.");
  expect(sampleSummary("Pick sites. Keep them apart. Which ones?")).toBe("Pick sites. Keep them apart. Which ones?");
  expect(sampleSummary("One long question with no full stop")).toBe("One long question with no full stop");
});

test("a session closed to make room says so", () => {
  expect(copy.site.endedSentence("made room")).toBe("This session closed to make room for a new one.");
});

test("the depots fixture reduces cleanly and every new cut occurs", () => {
  const text = readFileSync(new URL("../fixtures/depots.jsonl", import.meta.url), "utf8");
  const depots: Raw[] = text
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line));
  expect(depots.filter((e) => JSON.stringify(e).includes("\u2014"))).toEqual([]);
  const s = reduceEvents(depots.map((e, i) => ({ ...e, seq: i })));
  expect(s.status).toBe("idle");
  expect(s.order).toEqual(["Candidate towns and conflicts", "Depot decision by town"]);
  expect(Object.keys(s.jobs)).toEqual(["q1"]);
  expect(s.jobs.q1).toMatchObject({ state: "done", atoms: 12 });
  expect(s.fit?.verdict).toBe("fits");

  // the run is the recorded one the record view draws
  const record = JSON.parse(readFileSync(new URL("../fixtures/record-depots.json", import.meta.url), "utf8"));
  expect(s.jobs.q1.atoms).toBe(record.atoms);
  expect(s.jobs.q1.result?.best_nodes).toEqual([...record.record.readings.best.items].sort());
  expect(s.jobs.q1.result?.best_weight).toBe(record.record.readings.best.score);

  for (const cut of ["asked", "step-running", "streaming", "job-queued", "job-running", "job-done", "first-output"]) {
    expect(applyCut(depots, cut).length, cut).toBeGreaterThan(0);
  }

  const deltas = depots.filter((e) => e.type === "agent.delta");
  expect(deltas).toHaveLength(3);
  const sent: Record<number, number> = {};
  for (const d of deltas) {
    expect(d.data.offset).toBe(sent[d.data.index] ?? 0);
    sent[d.data.index] = d.data.offset + d.data.text.length;
  }
  const answer = depots.findLast((e) => e.type === "agent.text" && e.agent === "orchestrator")!;
  expect(deltas.map((d) => d.data.text).join("")).toBe(answer.data.text);
});
