import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import * as copy from "../../src/copy";
import { applyCut } from "./cuts";
import { reduceEvents, reduceSession } from "../../src/session/reduce";
import { conversationNodes, revealNext } from "../../src/session/Conversation";
import { Inspector } from "../../src/session/Inspector";
import {
  latestRecorded,
  opensWorkspace,
  QUANTUM_TAB,
  sameRun,
  selectConversation,
  selectJobCard,
  selectLive,
  selectPlan,
  selectRuns,
  selectSteps,
  selectTabs,
  type ConversationItem,
  type Tab,
} from "../../src/session/select";
import type { SessionState, QuantumRecordData } from "../../src/session/types";
import type { WireEvent } from "../../src/state/types";

type Raw = Omit<WireEvent, "seq">;

const load = (name: string): Raw[] =>
  readFileSync(new URL(`../fixtures/${name}`, import.meta.url), "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line));

const depots = load("depots.jsonl");
const portfolio = load("portfolio.jsonl");
const RECORD: QuantumRecordData = JSON.parse(readFileSync(new URL("../fixtures/record-depots.json", import.meta.url), "utf8"));

const seqd = (list: Raw[], from = 0): WireEvent[] => list.map((e, i) => ({ ...e, seq: from + i }));
const ev = (type: string, data: any, agent = "orchestrator", at = 100): Raw => ({ type, at, agent, data });
const at = (cut: string) => reduceEvents(seqd(applyCut(depots, cut)));
/** Events after the state's last one, numbered on from it. */
const then = (s: SessionState, ...list: Raw[]) => reduceEvents(seqd(list, s.lastSeq + 1), s);
/** A streamed fragment, which carries the last logged event's id, as the browser's event stream gives it. */
const delta = (s: SessionState, text: string, offset: number, index = 0) =>
  reduceSession(s, { ...ev("agent.delta", { text, index, offset }), seq: s.lastSeq });

const asked = () => reduceEvents(seqd([ev("session.started", { budget_usd: 6 }, "web"), ev("user.message", { text: "Go", files: [] }, "user")]));
const started = (name: string, input: any, at = 100, agent = "orchestrator") => ev("tool.started", { name, input }, agent, at);
const finished = (name: string, at = 100, text = "", agent = "orchestrator") => ev("tool.finished", { name, is_error: false, text }, agent, at);
const job = (state: string, at: number, extra: object = {}) =>
  ev("quantum.job", { job_id: "q1", state, backend: "local", emulator: "QuTiP exact", atoms: 12, shots: 500, weights_used: true, elapsed_s: 0, expected_s: [3, 90], replayed: false, ...extra }, "orchestrator", at);

type Steps = Extract<ConversationItem, { kind: "steps" }>;
const groups = (items: ConversationItem[]) => items.filter((i): i is Steps => i.kind === "steps");
const kinds = (items: ConversationItem[]) => items.map((i) => i.kind);
const END = depots.at(-1)!.at;

/* Streaming */

test("deltas build the streaming buffer and agent.text replaces it", () => {
  const s = delta(delta(asked(), "Open ", 0), "seven", 5);
  expect(s.streaming?.text).toBe("Open seven");
  expect(s.lastSeq).toBe(asked().lastSeq);
  const t = then(s, ev("agent.text", { text: "Open seven depots." }));
  expect(t.streaming).toBeNull();
  expect(t.entries.filter((e) => e.kind === "text")).toEqual([{ kind: "text", text: "Open seven depots." }]);
});

test("a burst of streamed text plays out in about a second, then keeps pace", () => {
  const frames = (from: number, to: number) => {
    let n = 0;
    for (let shown = from; shown < to; n++) {
      const next = revealNext(shown, to);
      expect(next).toBeGreaterThan(shown);
      expect(next).toBeLessThanOrEqual(to);
      shown = next;
    }
    return n;
  };
  // two thousand characters at once take between half a second and a second and a half at 60 frames a second
  expect(frames(0, 2000)).toBeGreaterThan(30);
  expect(frames(0, 2000)).toBeLessThan(90);
  // a fragment of a few characters shows in a frame or two
  expect(frames(2000, 2004)).toBeLessThanOrEqual(2);
  expect(revealNext(10, 11)).toBe(11);
  expect(revealNext(0, 1500)).toBe(100);
});

test("streamed text on a screen held at a fixed time shows whole, with the caret at its end", () => {
  const item: ConversationItem = { kind: "text", key: "streaming", text: "Open seven depots", streaming: true };
  const html = renderToStaticMarkup(
    createElement("div", null, ...conversationNodes({ items: [item], now: 100, instant: true, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })),
  );
  expect(html).toMatch(/Open seven depots<span[^>]*data-caret/);
});

test("a reconnect mid-stream never leaves stale text", () => {
  let s = delta(delta(asked(), "Hel", 0), "rld", 8);
  expect(s.streaming).toBeNull();
  expect(selectLive(s)).toEqual({ kind: "thinking" });
  s = delta(s, "!", 11);
  expect(s.streaming).toBeNull();
  const items = selectConversation(then(s, ev("agent.text", { text: "Hello world" })), 100, {});
  expect(items.filter((i) => i.kind === "text").map((i) => i.kind === "text" && i.text)).toEqual(["Hello world"]);
  expect(items.some((i) => i.kind === "text" && i.streaming)).toBe(false);
});

test("a page opened mid-block waits for the whole text", () => {
  const s = delta(asked(), "the middle of a sentence", 40);
  expect(s.streaming).toBeNull();
  expect(selectConversation(s, 100, {}).at(-1)?.kind).toBe("thinking");
  expect(delta(s, "Next", 0, 1).streaming).toEqual({ text: "Next", index: 1, block: 4 });
});

test("a new content block starts a new paragraph", () => {
  expect(delta(delta(asked(), "a", 0, 0), "b", 0, 1).streaming?.text).toBe("a\n\nb");
});

test("tool.started, session.finished, session.error and session.closed clear the buffer", () => {
  const s = delta(asked(), "Open", 0);
  expect(then(s, started("read", { file_path: "/workspace/inputs/a.csv" })).streaming).toBeNull();
  expect(then(s, ev("session.finished", {})).streaming).toBeNull();
  expect(then(s, ev("session.error", { message: "The model service failed." }, "web")).streaming).toBeNull();
  expect(then(s, ev("session.closed", { reason: "session ended" }, "web")).streaming).toBeNull();
});

test("a delta after the session ended is ignored", () => {
  const s = then(asked(), ev("session.closed", { reason: "session ended" }, "web"));
  expect(delta(s, "late", 0)).toBe(s);
});

/* Step groups */

test("steps between texts form one group; text closes it", () => {
  const s = then(
    asked(),
    ev("agent.text", { text: "First." }),
    started("read", { file_path: "/workspace/inputs/a.csv" }, 101),
    finished("read", 102),
    started("bash", { command: "ls", description: "List the files" }, 103),
    finished("bash", 104, '{"output": "a.csv", "exit_code": 0}'),
    ev("agent.text", { text: "Second." }),
    started("read", { file_path: "/workspace/inputs/b.csv" }, 105),
  );
  const items = selectConversation(s, 106, {});
  expect(kinds(items)).toEqual(["user", "text", "steps", "text", "steps"]);
  const [first, second] = groups(items);
  expect(first.rows.map((r) => r.label)).toEqual(["Read a.csv", "List the files"]);
  expect(first.finished).toBe(true);
  expect(first.key).toBe(`g${s.steps[0].id}`);
  expect(second.rows).toMatchObject([{ label: "Reading b.csv", status: "running", live: true, duration: "1 s" }]);
  expect(second.finished).toBe(false);
});

test("run_quantum ends its group and its job card stands alone", () => {
  const items = selectConversation(at("job-running"), END, {});
  const k = items.findIndex((i) => i.kind === "steps" && i.rows.at(-1)?.label === "Sent quantum run 1");
  expect(k).toBeGreaterThan(0);
  expect(items[k + 1]).toMatchObject({ kind: "job", job: { id: "q1", stage: 2 } });

  const all = selectConversation(at("all"), END, {});
  const status = groups(all).find((g) => g.rows.some((r) => r.label === "Checked quantum run 1"))!;
  expect(status.rows[0].label).toBe("Checked quantum run 1");
  expect(all.indexOf(status)).toBeGreaterThan(all.findIndex((i) => i.kind === "job"));
});

test("cards published during a group follow it", () => {
  const items = selectConversation(at("all"), END, {});
  const first = groups(items)[0];
  expect(first.rows.map((r) => r.label)).toEqual([
    "Read candidate_towns.csv",
    "Check the town data for gaps",
    "Calculate distances between the 12 towns",
    "Published Candidate towns and conflicts",
  ]);
  const k = items.indexOf(first);
  expect(items[k + 1]).toMatchObject({ kind: "output", title: "Candidate towns and conflicts", kindLabel: "Map" });
  expect(items[k + 2]).toMatchObject({ kind: "text" });
  expect(items.filter((i) => i.kind === "output").map((i) => i.kind === "output" && i.title)).toEqual([
    "Candidate towns and conflicts",
    "Depot decision by town",
  ]);
});

test("the plan appears once, where it was first written", () => {
  const s = at("all");
  const items = selectConversation(s, END, {});
  const plans = items.filter((i) => i.kind === "plan");
  expect(plans).toHaveLength(1);
  expect(kinds(items).slice(0, 3)).toEqual(["user", "text", "plan"]);
  expect(plans[0]).toMatchObject({ rows: selectPlan(s) });
  expect(selectPlan(s).every((r) => r.status === "done")).toBe(true);
  // while it works, the item in progress reads in its active form
  expect(selectPlan(at("step-running"))[0]).toEqual({ label: "Checking the town data and the distances", status: "current" });
});

test("the verdict is left to the final answer, not repeated in the conversation", () => {
  expect(selectConversation(at("all"), END, {}).filter((i) => (i.kind as string) === "fit")).toHaveLength(0);
});

test("a finished group has a summary sentence", () => {
  const first = groups(selectConversation(at("all"), END, {}))[0];
  expect(first.finished).toBe(true);
  expect(first.summary.count).toBe("4 steps");
  expect(first.summary.text.startsWith("Read candidate_towns.csv, check the town data for gaps, calculate")).toBe(true);
  expect(first.summary.duration).toBeDefined();
  // an initialism keeps its capitals
  const s = then(asked(), started("bash", { command: "ls", description: "List the files" }, 101), finished("bash", 102, '{"output": "", "exit_code": 0}'),
    started("bash", { command: "head x.csv", description: "CSV header check" }, 103), finished("bash", 104, '{"output": "", "exit_code": 0}'));
  expect(groups(selectConversation(then(s, ev("agent.text", { text: "Done." })), 105, {}))[0].summary).toEqual({
    count: "2 steps",
    text: "List the files, CSV header check",
    duration: "3 s",
    mark: "done",
  });
});

test("running rows read in the present tense", () => {
  const bash = groups(selectConversation(at("step-running"), END, {})).flatMap((g) => g.rows).find((r) => r.status === "running");
  expect(bash?.label).toBe("Check the town data for gaps");
  const s = then(asked(), started("read", { file_path: "/workspace/inputs/candidate_towns.csv" }, 101));
  expect(groups(selectConversation(s, 102, {}))[0].rows[0].label).toBe("Reading candidate_towns.csv");
});

test("quantum rows name their run and stage", () => {
  const s = then(
    asked(),
    started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 101),
    job("queued", 102),
    finished("run_quantum", 102, '{"job_id": "q1"}'),
    started("quantum_status", { job_id: "q1", wait_s: 60 }, 103),
  );
  const rows = groups(selectConversation(s, 104, {})).flatMap((g) => g.rows);
  expect(rows.map((r) => r.label)).toEqual(["Sent quantum run 1", "Waiting for quantum run 1, waiting for this server’s emulator"]);
  const done = then(s, job("done", 110, { elapsed_s: 7 }), finished("quantum_status", 110, '{"job_id": "q1", "state": "done"}'));
  expect(groups(selectConversation(done, 111, {})).flatMap((g) => g.rows).map((r) => r.label)).toEqual(["Sent quantum run 1", "Checked quantum run 1"]);
  // before its job is known, the start reads as starting
  const starting = then(asked(), started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 101));
  expect(groups(selectConversation(starting, 101, {}))[0].rows[0].label).toBe("Starting a quantum run");
  expect(copy.site.quantumWaiting("2", copy.site.stagePhrase.cloud.queued)).toBe("Waiting for quantum run 2, queued on Pasqal’s cloud");
});

/* The live line */

test("exactly one live line with parallel running steps", () => {
  const s = then(asked(), started("read", { file_path: "/workspace/inputs/a.csv" }, 101), started("read", { file_path: "/workspace/inputs/b.csv" }, 102));
  const rows = groups(selectConversation(s, 103, {})).flatMap((g) => g.rows);
  expect(rows.map((r) => r.status)).toEqual(["running", "running"]);
  expect(rows.filter((r) => r.live).map((r) => r.id)).toEqual([s.steps[1].id]);
  expect(selectLive(s)).toEqual({ kind: "step", id: s.steps[1].id });
});

test("the live line falls back to the stream, then to thinking", () => {
  const streaming = delta(asked(), "Open", 0);
  expect(selectLive(streaming)).toEqual({ kind: "stream" });
  const items = selectConversation(streaming, 100, {});
  expect(items.at(-1)).toEqual({ kind: "text", key: "streaming", text: "Open", streaming: true });
  expect(items.some((i) => i.kind === "thinking")).toBe(false);

  expect(selectLive(asked())).toEqual({ kind: "thinking" });
  expect(selectConversation(asked(), 100, {}).at(-1)?.kind).toBe("thinking");

  const idle = then(asked(), ev("agent.text", { text: "Done." }), ev("session.finished", {}));
  expect(selectLive(idle)).toBeNull();
  expect(selectConversation(idle, 100, {}).some((i) => i.kind === "thinking")).toBe(false);
});

test("an orchestrator step during the verifier goes to its own group", () => {
  const s = reduceEvents(seqd(portfolio.slice(0, 46)));
  const all = groups(selectConversation(s, 0, {}));
  const orchestrator = all.find((g) => g.rows.some((r) => r.label === "Read problem.json"))!;
  const verifier = all.find((g) => g.rows.some((r) => r.label === "Read q1.json"))!;
  expect(orchestrator.verifier).toBeUndefined();
  expect(orchestrator.rows.every((r) => !r.verifier)).toBe(true);
  expect(verifier.verifier?.title).toBe(copy.groupTitle("verifier", "Check the selection, the weights and the quantum result"));
  expect(verifier.rows).toMatchObject([{ label: "Read q1.json", verifier: true }]);
});

test("verifier text fills its group", () => {
  const s = reduceEvents(seqd(portfolio));
  const verifier = groups(selectConversation(s, 0, {})).find((g) => g.verifier)!;
  expect(verifier.verifier?.texts).toEqual([portfolio[44].data.text]);
  // the returned report stands in when the verifier wrote nothing of its own
  const quiet = reduceEvents(seqd(portfolio.filter((_e, i) => i !== 44)));
  expect(groups(selectConversation(quiet, 0, {})).find((g) => g.verifier)?.verifier?.texts).toEqual([portfolio[45].data.text]);
});

/* Stop */

/** The check and cross glyphs' strokes, as rendered. */
const CHECK = 'd="M3.5 8.5 6.5 11.5 12.5 4.5"';
const CROSS = 'd="M4.25 4.25 11.75 11.75M11.75 4.25 4.25 11.75"';
const ALERT_HOLLOW = 'd="M8 4.9v3.6"';
const LOOP = 'd="M12.5 6A5 5 0 1 0 13 9"';

test("a stop closes every open step", () => {
  const s = then(asked(), started("bash", { command: "sleep 60", description: "Wait a minute" }, 101), job("queued", 102), ev("session.finished", { stopped: true }, "orchestrator", 103));
  expect(s.status).toBe("idle");
  expect(s.jobs.q1.state).toBe("queued");
  const items = selectConversation(s, 104, {});
  expect(groups(items).flatMap((g) => g.rows).some((r) => r.status === "running")).toBe(false);
  expect(items.at(-1)).toMatchObject({ kind: "closing", text: "Stopped." });
  expect(items.some((i) => i.kind === "thinking")).toBe(false);

  // a stop while the verifier works ends its group too, so a later turn never shows it unfinished
  const delegated = then(
    asked(),
    ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }),
    started("read", { file_path: "/workspace/work/a.json" }, 101, "verifier"),
    ev("session.finished", { stopped: true }, "orchestrator", 102),
    ev("user.message", { text: "Carry on", files: [] }, "user", 103),
  );
  expect(delegated.status).toBe("working");
  expect(groups(selectConversation(delegated, 104, {})).find((g) => g.verifier)).toMatchObject({ finished: true, rows: [{ status: "stopped" }] });
});

/** What the agent library returns for a call a stop cut short, as a live session logged it. */
const CUT_SHORT =
  "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file edit, the new_string was NOT written to the file). STOP what you are doing and wait for the user to tell you how to proceed. Correction to the text above: this call was stopped while running, not refused before it ran. It may have run in part or in full, and its changes may have been written. No permission prompt was involved. Work it started elsewhere (a remote command, a background process) may still be running, so check before starting the same work again. The instruction to stop and wait still stands.";

test("a call a stop cut short reads as stopped, not failed", () => {
  const s = then(
    asked(),
    started("run_quantum", { problem_path: "/workspace/work/problem.json", backend: "cloud" }, 101),
    job("queued", 102),
    finished("run_quantum", 102, '{"job_id": "q1"}'),
    started("quantum_status", { job_id: "q1", wait_s: 300 }, 103),
    ev("tool.finished", { name: "quantum_status", is_error: true, text: CUT_SHORT }, "orchestrator", 110),
    ev("session.finished", { stopped: true }, "orchestrator", 110),
  );
  const rows = groups(selectConversation(s, 111, {})).flatMap((g) => g.rows);
  expect(rows.map((r) => [r.label, r.status])).toEqual([
    ["Sent quantum run 1", "done"],
    ["Waiting for quantum run 1", "stopped"],
  ]);
  const step = selectSteps(s).at(-1)!;
  expect(step.status).toBe("stopped");
  // the library's message is about permission prompts and never shown as the step's output
  expect(step.output).toBeFalsy();
});

test("a verifier a stop cut short reads as stopped, and its report is not the library's message", () => {
  const s = then(
    asked(),
    ev("agent.delegated", { subagent_type: "verifier", description: "Independent recomputation" }),
    started("bash", { command: "python check.py", description: "Recompute the scores" }, 101, "verifier"),
    ev("tool.finished", { name: "bash", is_error: false, text: '{"output": "ok", "exit_code": 0}' }, "verifier", 102),
    ev("agent.returned", { subagent_type: "verifier", is_error: true, text: CUT_SHORT }, "orchestrator", 103),
    ev("session.finished", { stopped: true }, "orchestrator", 103),
  );
  const verifier = groups(selectConversation(s, 104, {})).find((g) => g.verifier)!;
  expect(verifier.summary.mark).toBe("stopped");
  expect(verifier.verifier).toEqual({ title: expect.any(String), texts: [] });
  expect(verifier.rows.map((r) => r.status)).toEqual(["done"]);
});

test("a step a stop cut off never reads as finished", () => {
  const s = then(
    asked(),
    started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 101),
    job("queued", 102),
    finished("run_quantum", 102, '{"job_id": "q1"}'),
    started("quantum_status", { job_id: "q1", wait_s: 60 }, 103),
    started("write", { file_path: "/workspace/outputs/report.md" }, 104),
    ev("session.finished", { stopped: true }, "orchestrator", 105),
  );
  const rows = groups(selectConversation(s, 106, {})).flatMap((g) => g.rows);
  expect(rows.map((r) => [r.label, r.status])).toEqual([
    ["Sent quantum run 1", "done"],
    ["Waiting for quantum run 1", "stopped"],
    ["Writing report.md", "stopped"],
  ]);
  const [, cut] = groups(selectConversation(s, 106, {}));
  expect(cut.summary).toMatchObject({ text: "Waiting for quantum run 1, writing report.md", mark: "stopped" });
  // the rows show a still dot, never a check, and the inspector says the step stopped
  const html = renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items: [{ ...cut, finished: false }], now: 106, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })));
  expect(html).not.toContain(CHECK);
  const steps = selectSteps(s);
  expect(steps.map((st) => st.status)).toEqual(["done", "stopped", "stopped"]);
  const inspector = renderToStaticMarkup(createElement(Inspector, { steps, selected: steps[2].id, onSelect: () => {}, onBack: () => {}, jobs: s.jobs, now: 106 }));
  expect(inspector).toContain(`<h3 class="t-title">Writing report.md</h3>`);
  expect(inspector).toContain(copy.STOPPED);
});

test("a refused start never claims the run a retry started", () => {
  const refusal = "The problem file has no nodes. Add at least one node and run it again.";
  const s = then(
    asked(),
    started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 101),
    ev("tool.finished", { name: "run_quantum", is_error: true, text: refusal }, "orchestrator", 102),
    started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 103),
    job("queued", 104),
    finished("run_quantum", 104, '{"job_id": "q1"}'),
  );
  const rows = groups(selectConversation(s, 105, {})).flatMap((g) => g.rows);
  expect(rows.map((r) => [r.label, r.status])).toEqual([
    ["Starting a quantum run", "failed"],
    ["Sent quantum run 1", "done"],
  ]);
  const steps = selectSteps(s);
  expect(steps.map((st) => st.jobId)).toEqual([undefined, "q1"]);
  const inspect = (id: number) => renderToStaticMarkup(createElement(Inspector, { steps, selected: id, onSelect: () => {}, onBack: () => {}, jobs: s.jobs, now: 105 }));
  expect(inspect(steps[0].id)).not.toContain(copy.site.jobTitle("q1"));
  expect(inspect(steps[1].id)).toContain(copy.site.jobTitle("q1"));
  // while the retry has not come back, its job is still found
  const waiting = then(asked(), started("run_quantum", { problem_path: "/workspace/work/problem.json" }, 101), job("queued", 102));
  expect(selectSteps(waiting)[0].jobId).toBe("q1");
});

test("a collapsed group shows the hollow mark when a step or the verifier failed", () => {
  const failedStep = then(
    asked(),
    started("bash", { command: "false", description: "Check the data" }, 101),
    finished("bash", 102, '{"output": "", "exit_code": 1}'),
    ev("agent.text", { text: "Done." }, "orchestrator", 103),
  );
  expect(groups(selectConversation(failedStep, 104, {}))[0].summary.mark).toBe("problem");
  const fine = then(asked(), started("bash", { command: "true", description: "Check the data" }, 101), finished("bash", 102, '{"output": "", "exit_code": 0}'), ev("agent.text", { text: "Done." }, "orchestrator", 103));
  expect(groups(selectConversation(fine, 104, {}))[0].summary.mark).toBe("done");

  const title = copy.groupTitle("verifier", "Check it");
  const broken = then(
    asked(),
    ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }),
    ev("agent.text", { error: "server_error", text: "" }, "verifier", 101),
    ev("agent.returned", { subagent_type: "verifier", is_error: true, text: "" }, "orchestrator", 102),
  );
  const [g] = groups(selectConversation(broken, 103, {}));
  expect(g).toMatchObject({ finished: true, summary: { count: "", text: `${title}. ${copy.apiError("server_error")}`, mark: "problem" } });
  const html = renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items: [g], now: 103, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })));
  expect(html).toContain(ALERT_HOLLOW);
  expect(html).not.toContain(CROSS);
  expect(html).not.toContain(CHECK);
});

/* Retries */

const OK = JSON.stringify({ output: "", exit_code: 0 });
const BAD = JSON.stringify({ output: "", exit_code: 1 });
/** A bash step that ran the command and finished with the result, at the given second. */
const ran = (command: string, result: string, t: number) => [started("bash", { command, description: "Solve it" }, t), finished("bash", t + 1, result)];
const said = (t: number) => ev("agent.text", { text: "Done." }, "orchestrator", t);

test("a failure retried with the same command folds into a quiet row", () => {
  const s = then(asked(), ...ran("cd /workspace/work && python solve.py --k 6", BAD, 101), ...ran("cd /workspace/work &&  python solve.py --k 6", OK, 103), said(105));
  const [g] = groups(selectConversation(s, 106, {}));
  expect(g.rows.map((r) => r.status)).toEqual(["recovered", "done"]);
  expect(g.rows[0].note).toBe("stopped with an error");
  expect(g.rows[1].note).toBeUndefined();
  expect(g.summary.mark).toBe("retried");
  expect(g.summary.count).toBe("2 steps");
  expect(g.summary.text).toBe("Solve it");
  expect(g.summary.retried).toBe("retried once");
  const html = renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items: [g], now: 106, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })));
  expect(html).toContain(LOOP);
  expect(html).not.toContain(ALERT_HOLLOW);
});

test("the same script with its arguments counts as the same run", () => {
  const s = then(asked(), ...ran("python3 solve.py --k 6", BAD, 101), ...ran("cd /workspace/work && uv run solve.py --k 6", OK, 103), said(105));
  expect(groups(selectConversation(s, 106, {}))[0].rows[0].status).toBe("recovered");
  expect(sameRun(s.steps[0], s.steps[1])).toBe(true);
  // other tools match on their whole input
  const r = then(asked(), started("read", { file_path: "/workspace/a.csv" }, 101), started("read", { file_path: "/workspace/a.csv" }, 102), started("read", { file_path: "/workspace/b.csv" }, 103));
  expect(sameRun(r.steps[0], r.steps[1])).toBe(true);
  expect(sameRun(r.steps[0], r.steps[2])).toBe(false);
});

test("a failure retried with a different command is not folded", () => {
  const s = then(asked(), ...ran("python solve.py --k 6", BAD, 101), ...ran("python solve.py --k 5", OK, 103), said(105));
  const [g] = groups(selectConversation(s, 106, {}));
  expect(g.rows.map((r) => r.status)).toEqual(["failed", "done"]);
  expect(g.summary.mark).toBe("problem");
  expect(g.summary.text).not.toContain("retried");
  expect(g.summary.retried).toBeUndefined();
  expect(g.rows[0].note).toBe("stopped with an error");
  // the inspector says so in ink and grey, with the hollow mark
  const steps = selectSteps(s);
  const inspector = renderToStaticMarkup(createElement(Inspector, { steps, selected: steps[0].id, onSelect: () => {}, onBack: () => {}, jobs: s.jobs, now: 106 }));
  expect(inspector).toContain(ALERT_HOLLOW);
  expect(inspector).toContain(copy.site.inspector.stoppedWithError);
  expect(inspector).not.toContain(CROSS);
});

test("a failure retried in a later group is not folded", () => {
  const s = then(asked(), ...ran("python solve.py --k 6", BAD, 101), said(103), ...ran("python solve.py --k 6", OK, 104), said(106));
  const [first, second] = groups(selectConversation(s, 107, {}));
  expect(first.summary.mark).toBe("problem");
  expect(second.summary.mark).toBe("done");
});

test("a failure as the last step is a problem", () => {
  const s = then(asked(), ...ran("python solve.py --k 6", OK, 101), ...ran("python solve.py --k 6", BAD, 103), said(105));
  const [g] = groups(selectConversation(s, 106, {}));
  expect(g.rows.map((r) => r.status)).toEqual(["done", "failed"]);
  expect(g.summary.mark).toBe("problem");
});

test("retried counts in words", () => {
  expect([1, 2, 3].map(copy.site.retried)).toEqual(["retried once", "retried twice", "retried 3 times"]);
});

test("a quantum step and its job card show the same elapsed time", () => {
  const s = reduceEvents(seqd(depots.slice(0, 29)));
  const now = depots[28].at + 5;
  const items = selectConversation(s, now, {});
  const row = groups(items).flatMap((g) => g.rows).find((r) => r.status === "running");
  const card = items.find((i): i is Extract<ConversationItem, { kind: "job" }> => i.kind === "job");
  expect(row?.label).toContain("quantum run 1");
  expect(row?.tone).toBe("quantum");
  expect(row?.duration).toBe(card?.job.elapsed);
  const html = renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items, now, instant: true, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })));
  expect(html.match(/data-quantum="true"/g)).toHaveLength(1);
  // a step with no run keeps its own time and colour
  const plain = groups(selectConversation(at("step-running"), END, {})).flatMap((g) => g.rows).find((r) => r.status === "running");
  expect(plain?.tone).toBeUndefined();
});

test("a job card reads Showing while the Quantum tab shows its run, as an output card does", () => {
  const s = reduceEvents(seqd(depots.slice(0, 29)));
  const now = depots[28].at + 5;
  const render = (currentRun?: string) =>
    renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items: selectConversation(s, now, {}), now, instant: true, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {}, currentRun })));
  const showing = render("q1");
  expect(showing).toContain(`>${copy.site.card.showing}<`);
  expect(showing).toMatch(/<button[^>]*aria-current="true"[^>]*>Quantum run 1</);
  const open = render(undefined);
  expect(open).not.toContain(`>${copy.site.card.showing}<`);
  expect(open).not.toContain("aria-current=\"true\"");
  expect(open).toContain(copy.site.quantum.open("1"));
});

test("a verifier group with no steps yet", () => {
  const title = copy.groupTitle("verifier", "Check it");
  const s = then(asked(), ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }));
  const [running] = groups(selectConversation(s, 100, {}));
  expect(running).toMatchObject({ rows: [], finished: false, verifier: { title, texts: [] }, summary: { count: "", text: title } });
  expect(running.summary.duration).toBeUndefined();

  const returned = then(s, ev("agent.returned", { subagent_type: "verifier", is_error: false, text: "Nothing to check." }, "orchestrator", 101));
  const [done] = groups(selectConversation(returned, 101, {}));
  expect(done).toMatchObject({ rows: [], finished: true, verifier: { texts: ["Nothing to check."] }, summary: { count: "", text: `${title}. Nothing to check.` } });
});

test("a subagent's error stays in its own group", () => {
  const s = then(
    asked(),
    ev("agent.delegated", { subagent_type: "verifier", description: "Check it" }),
    started("read", { file_path: "/workspace/work/a.json" }, 101),
    ev("agent.text", { error: "server_error", text: "" }, "verifier", 102),
    started("read", { file_path: "/workspace/work/b.json" }, 103),
  );
  const items = selectConversation(s, 104, {});
  expect(items.some((i) => i.kind === "notice")).toBe(false);
  const [verifier, orchestrator] = groups(items);
  expect(verifier.verifier?.error).toBe(copy.apiError("server_error"));
  // the orchestrator's group stays open across it
  expect(orchestrator.rows.map((r) => r.label)).toEqual(["Reading a.json", "Reading b.json"]);
});

test("a turn that ended on an error closes with its sentence once", () => {
  const s = then(asked(), ev("agent.text", { error: "server_error", text: "" }), ev("session.error", { message: "The model service failed." }, "web"));
  const items = selectConversation(s, 100, {});
  expect(items.filter((i) => i.kind === "notice")).toEqual([{ kind: "notice", key: "ended", lead: copy.site.endedSentence("server_error"), tone: "err" }]);
  expect(items.some((i) => i.kind === "closing")).toBe(false);
});

test("notices: a turn error and a budget end are ink, a failed session is crimson", () => {
  const notices = (s: SessionState) => selectConversation(s, 100, {}).filter((i) => i.kind === "notice");
  const turn = then(asked(), ev("agent.text", { error: "rate_limit", text: "" }), ev("session.finished", {}));
  const items = selectConversation(turn, 100, {});
  expect(notices(turn)).toEqual([
    {
      kind: "notice",
      key: expect.any(String),
      lead: "The model service did not answer this turn.",
      rest: "The model service is busy. Send your message again to carry on.",
      tone: "ink",
    },
  ]);
  expect(items.some((i) => i.kind === "closing")).toBe(false);

  const budget = then(asked(), ev("session.error", { subtype: "error_max_budget_usd" }, "web"), ev("session.closed", {}, "web"));
  expect(notices(budget)).toEqual([{ kind: "notice", key: "ended", ...copy.site.notice.budget, tone: "ink" }]);
  expect(copy.site.notice.budget.lead).toBe("This session reached its spending limit.");
  expect(selectConversation(budget, 100, {}).some((i) => i.kind === "closing")).toBe(false);

  const failed = then(asked(), ev("session.error", { subtype: "server_error" }, "web"));
  expect(notices(failed)).toMatchObject([{ tone: "err", lead: copy.site.endedSentence("server_error") }]);
  for (const s of [turn, budget, failed]) expect(selectConversation(s, 100, {}).some((i) => (i.kind as string) === "error")).toBe(false);
});

test("after a stop nothing in the conversation holds the still dot", () => {
  const render = (s: SessionState) =>
    renderToStaticMarkup(createElement("div", null, ...conversationNodes({ items: selectConversation(s, END, {}), now: END, instant: true, onStep: () => {}, onOpenOutput: () => {}, onOpenRun: () => {} })));
  const running = at("step-running");
  expect(render(running)).toContain("data-still");
  expect(render(then(running, ev("session.finished", { stopped: true })))).not.toContain("data-still");
});

/* Tabs */

const tabIds = (r: { tabs: Tab[] }) => r.tabs.map((t) => t.id);
const q1Done = depots.findLast((e) => e.type === "quantum.job" && e.data.job_id === "q1")!;
const report = (id: string, state: string, when: number, extra: object = {}): Raw => ({ ...q1Done, at: when, data: { ...q1Done.data, job_id: id, state, ...extra } });
/** The depot session with a second finished run, q2, and a third, q3, that was queued and then failed. */
const threeRuns = () =>
  then(at("all"), report("q2", "done", END + 1), report("q3", "queued", END + 2, { elapsed_s: 0 }), report("q3", "failed", END + 3, { elapsed_s: 0 }));

test("one Quantum tab holds every run, newest first", () => {
  const s = threeRuns();
  const records = { q1: RECORD, q2: RECORD };
  const quantum = selectTabs(s, records, {}, 0).tabs.filter((t) => t.kind === "quantum");
  expect(quantum).toHaveLength(1);
  expect(quantum[0]).toMatchObject({ id: QUANTUM_TAB, title: "Quantum", count: 3, hasRecord: true, at: s.jobs.q2.updatedAt });
  const runs = selectRuns(s, records, END + 10);
  expect(runs.map((r) => r.id)).toEqual(["q3", "q2", "q1"]);
  expect(runs[0]).toMatchObject({ title: "Run 3", status: "Did not start", look: "failed", hasRecord: false });
  expect(runs[2]).toMatchObject({ title: "Run 1", look: "done", hasRecord: true, atoms: 12, engine: "Pasqal emu-sv on this server, 12\u00a0atoms" });
  expect(runs[2].status).toBe(`Finished, ${selectJobCard(s.jobs.q1, END + 10).elapsed}`);
  // a run that never ran has no time of its own
  expect(selectJobCard(s.jobs.q3, END + 10).elapsed).toBeUndefined();
  // the run whose record came back last is the one the Quantum tab shows when it takes the selection
  expect(latestRecorded(s, records)?.id).toBe("q2");
  expect(latestRecorded(s, { q1: RECORD })?.id).toBe("q1");
  expect(latestRecorded(s, {})).toBeUndefined();
  const replayed = then(s, report("q4", "done", END + 4, { replayed: true }));
  expect(selectRuns(replayed, records, END + 10)[0].status).toBe(`Replayed from an earlier run, ${selectJobCard(replayed.jobs.q4, END + 10).elapsed}`);
});

test("a run that stopped after running says so", () => {
  const ran = then(at("job-running"), report("q1", "failed", END, { error: "The emulator ran out of memory." }));
  expect(ran.jobs.q1.runningAt).toBeDefined();
  expect(selectJobCard(ran.jobs.q1, END)).toMatchObject({ state: "Stopped with an error", look: "failed" });
  const closed = then(at("job-running"), ev("session.closed", { reason: "session ended" }, "web", END));
  expect(closed.jobs.q1).toMatchObject({ state: "failed" });
  expect(closed.jobs.q1.error).toBeUndefined();
  expect(selectJobCard(closed.jobs.q1, END).state).toBe("Did not finish");
});

test("a starting or failed run never takes the selection", () => {
  const running = at("job-running");
  expect(selectTabs(running, {}, {}, 0).selected).toBe("Candidate towns and conflicts");
  const failed = then(running, report("q1", "failed", END, { error: "The emulator ran out of memory." }));
  expect(selectTabs(failed, {}, {}, 0).selected).toBe("Candidate towns and conflicts");
  const done = then(running, report("q1", "done", END));
  expect(selectTabs(done, {}, {}, 0).selected).toBe("Candidate towns and conflicts");
  expect(selectTabs(done, { q1: RECORD }, {}, 0).selected).toBe(QUANTUM_TAB);
});

test("tabs: outputs then the Quantum tab, the newest selected unless picked after it", () => {
  const s = at("all");
  const newest = s.outputs["Depot decision by town"].versions[0].at;
  const r = selectTabs(s, { q1: RECORD }, {}, 0);
  expect(tabIds(r)).toEqual(["Candidate towns and conflicts", "Depot decision by town", QUANTUM_TAB]);
  expect(r.tabs[2]).toMatchObject({ title: "Quantum", kind: "quantum", count: 1, at: s.jobs.q1.updatedAt });
  expect(r.selected).toBe("Depot decision by town");
  expect(selectTabs(s, { q1: RECORD }, {}, 0, { id: QUANTUM_TAB, at: newest }).selected).toBe(QUANTUM_TAB);
  expect(selectTabs(s, { q1: RECORD }, {}, 0, { id: QUANTUM_TAB, at: newest - 1 }).selected).toBe("Depot decision by town");
  expect(selectTabs(s, { q1: RECORD }, {}, 0, { id: "record:q9", at: newest }).selected).toBe("Depot decision by town");
  // a newer output takes the selection from the pick
  const output = depots.find((e) => e.type === "output")!;
  const later = then(s, { ...output, at: END + 10, data: { ...output.data, title: "Depot costs", at: END + 10 } });
  expect(selectTabs(later, { q1: RECORD }, {}, 0, { id: QUANTUM_TAB, at: newest }).selected).toBe("Depot costs");
  // a run whose record has not come back is listed, at no time of its own
  expect(selectTabs(s, {}, {}, 0).tabs[2]).toMatchObject({ kind: "quantum", hasRecord: false, at: 0, unseen: false });
});

test("the Quantum tab is unseen until looked at", () => {
  const s = at("all");
  const tab = selectTabs(s, { q1: RECORD }, {}, 0).tabs[2];
  expect(tab.unseen).toBe(true);
  expect(selectTabs(s, { q1: RECORD }, { [QUANTUM_TAB]: tab.at }, 0).tabs[2].unseen).toBe(false);
  expect(selectTabs(s, { q1: RECORD }, { "Candidate towns and conflicts": 1 }, 0).tabs[0].unseen).toBe(false);
  // a later run's record makes it new again
  const more = then(s, report("q2", "done", END + 1));
  expect(selectTabs(more, { q1: RECORD, q2: RECORD }, { [QUANTUM_TAB]: tab.at }, 0).tabs[2].unseen).toBe(true);
});

test("a reopened session shows no dot for runs finished before it was opened", () => {
  expect(selectTabs(at("all"), { q1: RECORD }, {}, END).tabs[2].unseen).toBe(false);
});

test("opensWorkspace opens for the first output or the first record, not for a running run", () => {
  const output: Tab = { id: "a", title: "a", kind: "output", unseen: true, at: 1 };
  const output2: Tab = { ...output, id: "b", title: "b", at: 2 };
  const running: Tab = { id: QUANTUM_TAB, title: "Quantum", kind: "quantum", unseen: false, at: 0, count: 1, hasRecord: false };
  const recorded: Tab = { ...running, unseen: true, at: 3, hasRecord: true };
  expect(opensWorkspace([], [output], false)).toBe(true);
  expect(opensWorkspace([], [running], false)).toBe(false);
  expect(opensWorkspace([running], [running], false)).toBe(false);
  expect(opensWorkspace([running], [recorded], false)).toBe(true);
  expect(opensWorkspace([running], [output, running], false)).toBe(true);
  expect(opensWorkspace([output], [output, recorded], false)).toBe(true);
  expect(opensWorkspace([running], [recorded], true)).toBe(false);
  expect(opensWorkspace([], [output], true)).toBe(false);
  expect(opensWorkspace([output], [output, output2], false)).toBe(false);
  expect(opensWorkspace([output, recorded], [output, recorded, output2], false)).toBe(false);
});

test("an old session keeps its history, and one with no runs has no Quantum tab", () => {
  expect(selectTabs(at("first-output"), {}, {}, 0).tabs.some((t) => t.kind === "quantum")).toBe(false);
  const s = reduceEvents(seqd(portfolio));
  const quantum = selectTabs(s, {}, {}, 0);
  expect(quantum.tabs.filter((t) => t.kind === "quantum")).toMatchObject([{ count: 1, hasRecord: false, at: 0 }]);
  expect(quantum.selected).not.toBe(QUANTUM_TAB);
  const items = selectConversation(s, 0, {});
  const texts = portfolio.filter((e) => e.type === "agent.text" && e.agent === "orchestrator" && !e.data.error && e.data.text.trim());
  expect(items.filter((i) => i.kind === "user")).toHaveLength(s.turns.length);
  expect(items.filter((i) => i.kind === "text")).toHaveLength(texts.length);
  expect(items[0]).toMatchObject({ kind: "user", text: s.turns[0].text, files: s.turns[0].files });
  // each run is a card once
  expect(items.filter((i) => i.kind === "job")).toHaveLength(1);
});
