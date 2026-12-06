// One pure function per component of a session, turning its state into the props that component takes.

import * as copy from "../copy";
import { duration } from "../format";
import type { StreamStatus } from "../state/stream";
import { ORCHESTRATOR } from "./reduce";
import type { Fit, SessionState, OutputType, QJob, QuantumRecordData, Step } from "./types";

/** The reason a session that reached its spending limit ended with. */
const BUDGET = "error_max_budget_usd";

const span = (from?: number, to?: number) => (from != null && to != null ? duration(to - from) : undefined);
const label = (st: { name: string; input: unknown }) => copy.site.stepLabel(st.name, st.input);

/* Outputs */

/** The outputs in publishing order; one is unseen while its latest version is newer than the one last looked at. */
export function selectOutputs(s: SessionState, seen: Record<string, number>) {
  return s.order.map((title) => {
    const o = s.outputs[title];
    const latest = o.versions.at(-1)!;
    return { title, type: o.type, latest, versions: o.versions, unseen: (seen[title] ?? 0) < latest.version };
  });
}

/* Steps */

const WRITES = new Set(["write", "edit"]);
const PATH_ARGS = ["file_path", "path", "problem_path"];

/** A bash result's output and whether the command failed; any other result as it came. */
function result(st: Step): { output?: string; failed: boolean } {
  if (st.name === "bash" && st.text && !st.isError)
    try {
      const r = JSON.parse(st.text);
      if (typeof r?.output === "string") return { output: r.output, failed: r.exit_code !== 0 || !!r.timed_out };
    } catch {
      // a result cut short is shown as it is
    }
  return { output: st.text, failed: !!st.isError };
}

/** A tool's result as a record, or undefined when it is not one. */
function record(text?: string): Record<string, unknown> | undefined {
  try {
    const r = JSON.parse(text ?? "");
    return r && typeof r === "object" ? r : undefined;
  } catch {
    return undefined;
  }
}

const QUANTUM = new Set(["run_quantum", "quantum_status"]);

/**
 * The quantum run a step started or checked: the id it was asked about, else the one its result names, else (for a
 * start whose result has not come back, as it runs or once a stop cut it off) the first run reported after it began.
 * A start that came back without an id was refused and started no run.
 */
function jobOf(s: SessionState, st: Step): string | undefined {
  if (typeof st.input?.job_id === "string") return st.input.job_id;
  const named = record(st.text)?.job_id;
  if (typeof named === "string") return named;
  const waiting = st.finishedAt === undefined || st.stopped;
  return st.name === "run_quantum" && waiting ? Object.values(s.jobs).find((j) => j.startedAt >= st.startedAt)?.id : undefined;
}

/** A step's state: failed, running, stopped before its result came back, or done. */
function stepStatus(st: Step): "failed" | "running" | "stopped" | "done" {
  return result(st).failed ? "failed" : st.finishedAt === undefined ? "running" : st.stopped ? "stopped" : "done";
}

/** Every step the person can read, with the files each read or wrote. */
export function selectSteps(s: SessionState) {
  return s.steps.flatMap((st) => {
    if (!label(st)) return [];
    const status = stepStatus(st);
    const line = status === "stopped" ? rowLabel(s, st) : label(st);
    const paths: string[] = PATH_ARGS.map((k) => st.input?.[k]).filter((p) => typeof p === "string");
    const wrote = WRITES.has(st.name);
    const { output } = result(st);
    // a publish result is its summary on the first line, then the note and picture of the rendered view
    const version = st.name === "publish" ? record(st.text?.split("\n", 1)[0])?.version : undefined;
    return [
      {
        id: st.id,
        name: st.name,
        label: typeof version === "number" && version > 1 ? copy.site.republished(line, version) : line,
        jobId: QUANTUM.has(st.name) ? jobOf(s, st) : undefined,
        status,
        duration: span(st.startedAt, st.finishedAt),
        input: st.input,
        output,
        read: wrote ? [] : paths,
        wrote: wrote ? paths : [],
      },
    ];
  });
}

/* Quantum job */

/**
 * A job in words. Its elapsed time counts on from the last report while it is queued or running; a run that failed
 * before it ran has none, as it never ran. Its stage on the
 * track runs from queued (1) to results (3); a failed run stays at the stage it reached.
 */
export function selectJobCard(job: QJob, now: number, hasRecord = false) {
  const t = copy.site;
  const live = job.state === "queued" || job.state === "running";
  const stage: 0 | 1 | 2 | 3 = job.state === "done" ? 3 : job.state === "running" || (job.state === "failed" && job.ran) ? 2 : 1;
  return {
    id: job.id,
    stage,
    stages: t.stageNames,
    live,
    failed: job.state === "failed",
    replayed: job.replayed,
    line: t.jobLine(job.atoms, job.shots, ...job.expectedS),
    hasRecord,
    look: (job.state === "done" ? "done" : live ? "live" : "failed") as RunRow["look"],
    title: t.jobTitle(job.id),
    backend: t.emulatorLabels[job.emulator] ?? job.emulator,
    atoms: t.atoms(job.atoms),
    atomCount: job.atoms,
    shots: t.shots(job.shots),
    state: jobState(job, now),
    elapsed: job.state === "failed" && job.runningAt === undefined ? undefined : duration(job.elapsedS + (live ? Math.max(0, now - job.updatedAt) : 0)),
    expected: t.expected(...job.expectedS),
    statements: job.facts?.statements ?? [],
    error: job.error,
  };
}
export type JobView = ReturnType<typeof selectJobCard>;

/**
 * The job's state in words: waiting names another session's run, and a run past its usual range reads as slow. A
 * failed run that never ran did not start; one that ran stopped with its error, or, with none, did not finish.
 */
function jobState(job: QJob, now: number): string {
  const t = copy.site.jobStates;
  if (job.state === "failed") return job.runningAt === undefined ? t.notStarted : job.error ? t.stopped : t.failed;
  if (job.state === "done" && job.replayed) return t.replayed;
  if (job.state === "queued" && job.waiting) return t.waiting;
  if (job.state === "running" && job.runningAt != null && now - job.runningAt > job.expectedS[1]) return t.slow;
  return t[job.state];
}

/**
 * The todo list as the plan reads: the row in progress is current, in its active form, only while the agent works;
 * once it waits or the session ends, that row is paused and reads as written.
 */
export function selectPlan(s: SessionState) {
  const working = s.status === "working";
  return s.todos.map((td) => ({
    label: td.status === "in_progress" && working ? td.activeForm : td.content,
    status: td.status === "completed" ? ("done" as const) : td.status === "pending" ? ("planned" as const) : working ? ("current" as const) : ("paused" as const),
  }));
}

/* Conversation */

export type StepRow = {
  id: number;
  label: string;
  /** Recovered: it failed, then a later step in its group ran it the same way and finished. */
  status: ReturnType<typeof stepStatus> | "recovered";
  /** Said after the label of a step that failed. */
  note?: string;
  live: boolean;
  duration?: string;
  /** A step waiting on a quantum run draws its dot in the run's colour. */
  tone?: "quantum";
  verifier: boolean;
};

const SCRIPT = /\.(py|sh|R|js|mjs)$/;

/** A command's script and its arguments: its last segment from the first script file on, or undefined without one. */
function scriptCall(command: string): string | undefined {
  const words = command.split(/&&|;/).at(-1)!.trim().split(/\s+/);
  const at = words.findIndex((w) => SCRIPT.test(w));
  return at < 0 ? undefined : words.slice(at).join(" ");
}

/**
 * Whether two steps ran the same thing: two commands equal but for spacing, or calling the same script with the same
 * arguments; any other two steps the same tool with the same input.
 */
export function sameRun(a: Step, b: Step): boolean {
  const cmd = (st: Step) => (typeof st.input?.command === "string" ? st.input.command : "");
  if (a.name === "bash" && b.name === "bash") {
    const [x, y] = [cmd(a), cmd(b)];
    if (x.trim().split(/\s+/).join(" ") === y.trim().split(/\s+/).join(" ")) return true;
    const call = scriptCall(x);
    return call !== undefined && call === scriptCall(y);
  }
  return a.name === b.name && JSON.stringify(a.input) === JSON.stringify(b.input);
}

export type ConversationItem =
  | { kind: "user"; key: string; text: string; files: string[] }
  | { kind: "text"; key: string; text: string; streaming: boolean }
  /** A problem the person must act on: a turn the model service did not answer, the spending limit, a failed session. */
  | { kind: "notice"; key: string; lead: string; rest?: string; tone: "ink" | "err" }
  | {
      kind: "steps";
      key: string;
      verifier?: { title: string; texts: string[]; error?: string };
      rows: StepRow[];
      finished: boolean;
      /**
       * A finished group's line. Its mark is a problem when a step failed and was not retried the same way, or the
       * verifier failed; else a ring when a stop cut it short; else retried when a failed step was run again and worked.
       */
      summary: { count: string; text: string; retried?: string; duration?: string; mark: "done" | "retried" | "problem" | "stopped" };
    }
  | { kind: "output"; key: string; title: string; type: OutputType; url: string; kindLabel: string }
  | { kind: "plan"; key: string; rows: ReturnType<typeof selectPlan> }
  | { kind: "job"; key: string; job: JobView }
  | { kind: "thinking"; key: string }
  | { kind: "closing"; key: string; text: string };

export type LiveLine = { kind: "step"; id: number } | { kind: "stream" } | { kind: "thinking" } | null;

/** The one live line while the agent works: the step started last of those running, else the streaming text, else Thinking. */
export function selectLive(s: SessionState): LiveLine {
  if (s.status !== "working") return null;
  const running = s.steps.findLast((st) => st.finishedAt === undefined && st.name !== "todo_write");
  if (running) return { kind: "step", id: running.id };
  return s.streaming?.text.trim() ? { kind: "stream" } : { kind: "thinking" };
}

/** A run's number as people read it: "3" for q3. */
export const runNumber = (id: string) => id.replace(/^q/, "");

/**
 * A step's line: present tense while it runs, past tense once done. A step a stop cut off keeps its present tense,
 * as it never finished. A quantum step names its run, and while it waits, where the run is; a start that was refused
 * reads as the attempt it was.
 */
function rowLabel(s: SessionState, st: Step): string {
  const t = copy.site;
  const status = stepStatus(st);
  const unfinished = status === "running" || status === "stopped";
  const id = QUANTUM.has(st.name) ? jobOf(s, st) : undefined;
  if (st.name === "run_quantum") return id ? t.quantumSent(runNumber(id)) : status === "done" ? label(st) : t.quantumStarting;
  if (id && !unfinished) return t.quantumChecked(runNumber(id));
  if (id) {
    const job = s.jobs[id];
    const phrase = status === "running" && (job?.state === "queued" || job?.state === "running") ? t.stagePhrase[job.backend][job.state] : undefined;
    return t.quantumWaiting(runNumber(id), phrase);
  }
  return unfinished ? t.stepLabelLive(st.name, st.input) : label(st);
}

/** Steps shown together: the orchestrator's between two of its texts, or one subagent's from delegation to return. */
type Group = {
  kind: "group";
  key: string;
  agent: string;
  steps: Step[];
  title: string;
  texts: string[];
  report?: string;
  error?: string;
  /** A stop cut the subagent short. */
  stopped?: boolean;
  open: boolean;
};

function groupItem(s: SessionState, g: Group, now: number, live: LiveLine): ConversationItem {
  const t = copy.site;
  const running = g.steps.some((st) => st.finishedAt === undefined);
  const rows = g.steps.map((st, k): StepRow => {
    const open = st.finishedAt === undefined;
    const status = stepStatus(st);
    const recovered = status === "failed" && g.steps.slice(k + 1).some((later) => stepStatus(later) === "done" && sameRun(st, later));
    // a step waiting on a live quantum run counts the run's time, so it reads the same as the run's card
    const id = open && QUANTUM.has(st.name) ? jobOf(s, st) : undefined;
    const job = id ? s.jobs[id] : undefined;
    const quantum = job?.state === "queued" || job?.state === "running";
    return {
      id: st.id,
      label: rowLabel(s, st),
      status: recovered ? "recovered" : status,
      ...(status === "failed" && { note: t.STOPPED_WITH_ERROR }),
      live: live?.kind === "step" && live.id === st.id,
      duration: quantum ? selectJobCard(job, now).elapsed : open ? duration(Math.max(0, now - st.startedAt)) : span(st.startedAt, st.finishedAt),
      ...(quantum && { tone: "quantum" as const }),
      verifier: g.agent !== ORCHESTRATOR,
    };
  });
  const retried = rows.filter((r) => r.status === "recovered").length;
  // one sentence of the steps that were not retried; a label keeps its capital after the first only when it is an initialism such as CSV
  const text = rows
    .filter((r) => r.status !== "recovered")
    .map(({ label: line }, k) => (k && /^.\p{Ll}/u.test(line) ? line[0].toLowerCase() + line.slice(1) : line))
    .join(", ");
  const texts = g.texts.length || !g.report ? g.texts : [g.report];
  const mark =
    g.error || rows.some((r) => r.status === "failed")
      ? "problem"
      : g.stopped || rows.some((r) => r.status === "stopped")
        ? "stopped"
        : retried
          ? "retried"
          : "done";
  return {
    kind: "steps",
    key: g.key,
    ...(g.agent !== ORCHESTRATOR && { verifier: { title: g.title, texts, ...(g.error && { error: g.error }) } }),
    rows,
    finished: (!g.open || s.status !== "working") && !running,
    // a subagent that called no tool is summed up by what it was asked and what it said
    summary: rows.length
      ? {
          count: t.inspector.steps(rows.length),
          text,
          ...(retried && { retried: t.retried(retried) }),
          duration: running ? undefined : span(g.steps[0].startedAt, Math.max(...g.steps.map((st) => st.finishedAt!))),
          mark,
        }
      : { count: "", text: [g.title, ...texts, ...(g.error ? [g.error] : [])].join(". "), mark },
  };
}

/**
 * The conversation in the order it happened. The orchestrator's steps between two of its texts form one group; a
 * card published while that group is open follows it, so a group is never split. A quantum run's card stands alone:
 * the step that started it ends its group. A subagent's steps form a group of their own from delegation to return.
 * The live line, or the streaming text, comes last.
 */
export function selectConversation(s: SessionState, now: number, records: Record<string, unknown>): ConversationItem[] {
  const t = copy.site;
  const steps = new Map(s.steps.map((st) => [st.id, st]));
  const out: (ConversationItem | Group)[] = [];
  const subagents = new Map<string, Group>();
  let main: Group | undefined;
  let held: ConversationItem[] = [];
  let turn = -1;
  /** Ends every subagent's group, as a new turn or a stop leaves none of them working. */
  const closeSubagents = () => {
    for (const g of subagents.values()) g.open = false;
    subagents.clear();
  };
  const close = () => {
    if (!main) return;
    main.open = false;
    out.push(...held);
    main = undefined;
    held = [];
  };
  const card = (item: ConversationItem) => void (main ? held : out).push(item);
  const group = (agent: string, key: string, title = ""): Group => {
    const g: Group = { kind: "group", key, agent, steps: [], title, texts: [], open: true };
    out.push(g);
    return g;
  };
  const own = (agent: string, key: string) => {
    if (!subagents.has(agent)) subagents.set(agent, group(agent, key, copy.groupTitle(agent, "")));
    return subagents.get(agent)!;
  };

  s.entries.forEach((en, i) => {
    switch (en.kind) {
      case "user": {
        close();
        closeSubagents();
        turn = en.turn;
        const tu = s.turns[en.turn];
        out.push({ kind: "user", key: `u${en.turn}`, text: tu.text, files: tu.files });
        return;
      }
      case "text":
        close();
        out.push({ kind: "text", key: `t${i}`, text: en.text, streaming: false });
        return;
      case "error":
        // a subagent's error is a line of its own group
        if (en.agent !== ORCHESTRATOR) {
          own(en.agent, `d${i}`).error = copy.apiError(en.error);
          return;
        }
        close();
        // a turn that ended on the error says so once, in its closing line
        if (s.turns[turn]?.ended === undefined) out.push({ kind: "notice", key: `e${i}`, ...t.notice.turnError(en.error, s.ownKey), tone: "ink" });
        return;
      case "subtext":
        subagents.get(en.agent)?.texts.push(en.text);
        return;
      case "delegated":
        close(); // the subagent's group follows the orchestrator's steps before it, never inside them
        subagents.set(en.agent, group(en.agent, `d${i}`, copy.groupTitle(en.agent, en.description)));
        return;
      case "returned": {
        const g = subagents.get(en.agent);
        if (g) Object.assign(g, { open: false, report: en.text, stopped: en.stopped });
        subagents.delete(en.agent);
        return;
      }
      case "step": {
        const st = steps.get(en.id)!;
        if (st.agent === ORCHESTRATOR) {
          main ??= group(ORCHESTRATOR, `g${st.id}`);
          main.steps.push(st);
          if (st.name === "run_quantum") close();
        } else {
          own(st.agent, `g${st.id}`).steps.push(st);
        }
        return;
      }
      case "output": {
        const o = s.outputs[en.title];
        const latest = o.versions.at(-1)!;
        if (latest.version === en.version)
          card({ kind: "output", key: `o:${en.title}`, title: en.title, type: o.type, url: latest.url, kindLabel: t.outputKind(o.type, latest.version) });
        return;
      }
      case "plan":
        card({ kind: "plan", key: "plan", rows: selectPlan(s) });
        return;
      case "fit": // the final answer states the verdict, so the conversation does not repeat it
        return;
      case "job":
        close(); // a run started in parallel with another call
        out.push({ kind: "job", key: `j:${en.id}`, job: selectJobCard(s.jobs[en.id], now, en.id in records) });
        return;
      case "stopped":
        close();
        closeSubagents();
        out.push({ kind: "closing", key: `c${i}`, text: t.STOPPED });
        return;
    }
  });
  close();

  const live = selectLive(s);
  const items = out.map((x) => (x.kind === "group" ? groupItem(s, x, now, live) : x));
  // only session.error sets a turn's end: the spending limit is said in ink, any other failure in crimson
  const ended = s.turns.at(-1)?.ended;
  if (ended === BUDGET) items.push({ kind: "notice", key: "ended", ...t.notice.budget, tone: "ink" });
  else if (ended !== undefined) items.push({ kind: "notice", key: "ended", lead: t.endedSentence(ended, s.ownKey), tone: "err" });
  if (s.streaming?.text.trim()) items.push({ kind: "text", key: "streaming", text: s.streaming.text, streaming: true });
  else if (live?.kind === "thinking") items.push({ kind: "thinking", key: "thinking" });
  return items;
}

/* Workspace tabs */

export type Tab = {
  id: string;
  title: string;
  kind: "output" | "quantum";
  unseen: boolean;
  at: number;
  /** The Quantum tab's number of runs. */
  count?: number;
  /** Whether any of the Quantum tab's runs has its record loaded. */
  hasRecord?: boolean;
};

/** The id of the one tab that holds every quantum run. */
export const QUANTUM_TAB = "quantum";

/** The run that finished last of those whose record is loaded: the one whose record moves the selection to the Quantum tab. */
export function latestRecorded(s: SessionState, records: Record<string, QuantumRecordData>): QJob | undefined {
  return Object.values(s.jobs)
    .filter((j) => j.state === "done" && j.id in records)
    .reduce<QJob | undefined>((a, j) => (!a || j.updatedAt >= a.updatedAt ? j : a), undefined);
}

/**
 * The workspace's tabs: the outputs in publishing order, then, once the session has a quantum run, the Quantum tab.
 * The Quantum tab's time is that of the latest finished run whose record is loaded, so a run that is starting, running
 * or has failed never takes the selection; it is unseen until looked at, unless that run finished before the session
 * was opened. The newest tab is selected unless the person picked one after it appeared; `picked.at` is the newest
 * tab's time when they picked.
 */
export function selectTabs(
  s: SessionState,
  records: Record<string, QuantumRecordData>,
  seen: Record<string, number>,
  opened: number,
  picked?: { id: string; at: number },
): { tabs: Tab[]; selected?: string } {
  const jobs = Object.values(s.jobs);
  const at = latestRecorded(s, records)?.updatedAt ?? 0;
  const tabs: Tab[] = selectOutputs(s, seen).map((o): Tab => ({ id: o.title, title: o.title, kind: "output", unseen: o.unseen, at: o.latest.at }));
  if (jobs.length)
    tabs.push({
      id: QUANTUM_TAB,
      title: copy.site.quantum.title,
      kind: "quantum",
      unseen: at > Math.max(opened, seen[QUANTUM_TAB] ?? 0),
      at,
      count: jobs.length,
      hasRecord: jobs.some((j) => j.id in records),
    });
  const newest = tabs.reduce<Tab | undefined>((a, tab) => (!a || tab.at >= a.at ? tab : a), undefined);
  const keep = picked && newest && picked.at >= newest.at && tabs.some((tab) => tab.id === picked.id);
  return { tabs, selected: keep ? picked.id : newest?.id };
}

/**
 * Whether new tabs open the workspace: the first output, or the first run with a record, unless the person closed it.
 * A Quantum tab whose runs are still going, or failed, never opens it by itself.
 */
export function opensWorkspace(before: Tab[], after: Tab[], closedByUser: boolean): boolean {
  if (closedByUser) return false;
  const output = (tabs: Tab[]) => tabs.some((tab) => tab.kind === "output");
  const record = (tabs: Tab[]) => tabs.some((tab) => tab.hasRecord);
  return (output(after) && !output(before)) || (record(after) && !record(before));
}

/** A quantum run as the Quantum tab lists it. */
export type RunRow = {
  id: string;
  /** "Run 3" */
  title: string;
  /** "Finished, 11 s", "Did not start", "Running" */
  status: string;
  /** "Pasqal emu-sv on this server, 14 atoms" */
  engine: string;
  atoms: number;
  look: "done" | "live" | "failed";
  hasRecord: boolean;
  error?: string;
};

/** The session's quantum runs, newest first. */
export function selectRuns(s: SessionState, records: Record<string, QuantumRecordData>, now: number): RunRow[] {
  return Object.values(s.jobs)
    .reverse()
    .map((job): RunRow => {
      const c = selectJobCard(job, now);
      return {
        id: job.id,
        title: copy.site.quantum.runTitle(runNumber(job.id)),
        status: job.state === "done" ? `${c.state}, ${c.elapsed}` : c.state,
        // the count keeps its unit on its line
        engine: `${c.backend}, ${c.atoms.replace(" ", "\u00a0")}`,
        atoms: job.atoms,
        look: c.look,
        hasRecord: job.id in records,
        ...(job.error && { error: job.error }),
      };
    });
}

/* Status */

/**
 * The session's state in words, and its dot: crimson only when the session failed, a ring once it has ended or the
 * connection is lost, cobalt while a quantum run is queued or running (a stop leaves a submitted run going), the live
 * colour while the agent works. After an error Retry continues in a new session; after a lost connection it reconnects.
 */
export function selectStatus(s: SessionState, connection: StreamStatus, now: number) {
  const w = copy.site.status;
  const failed = s.status === "ended" && s.failed && s.ended !== BUDGET;
  const job = Object.values(s.jobs).findLast((j) => j.state === "queued" || j.state === "running");
  const dot = failed
    ? ("error" as const)
    : s.status === "ended" || connection === "closed"
      ? ("ended" as const)
      : job
        ? ("quantum" as const)
        : s.status === "working"
          ? ("working" as const)
          : ("idle" as const);
  const pick = (word: Exclude<keyof typeof w, "quantum">) => ({ word: w[word], retry: word === "lost" || word === "failed", dot });
  if (s.status === "ended") return pick(failed ? "failed" : "ended");
  if (connection === "reconnecting") return pick("reconnecting");
  if (connection === "closed") return pick("lost");
  if (s.lastSeq < 0) return pick("connecting");
  if (job) {
    const card = selectJobCard(job, now);
    return { word: w.quantum(runNumber(job.id), card.state, card.elapsed!), retry: false, dot };
  }
  return pick(s.status === "working" ? "running" : "ready");
}

const SHAPES = { fits: "filled", partly_fits: "half", does_not_fit: "hollow" } as const;

/** The one mark of a verdict, beside its words wherever it shows: filled fits, half filled partly fits, hollow does not. */
export const verdictShape = (v: Fit["verdict"]) => SHAPES[v];

/* Composer */

/** Why the composer is off, or nothing while it can send. */
export function selectComposer(s: SessionState) {
  const ended = copy.site.endedSentence(s.turns.at(-1)?.ended ? undefined : s.ended, s.ownKey);
  return { disabled: s.status === "ended" ? ended : s.status === "working" ? copy.site.WORKING : undefined };
}
