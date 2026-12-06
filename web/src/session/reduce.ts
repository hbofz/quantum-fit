// Folds a session's event stream into its state. Pure: a new state for each
// event, the old one untouched.

import { closeAll, editGroup, editTurn, push } from "../state/reduce";
import type { WireEvent } from "../state/types";
import type { Entry, SessionState, OutputVersion, QJob, Step, Todo } from "./types";

export const ORCHESTRATOR = "orchestrator";

export const initialSession: SessionState = {
  turns: [],
  outputs: {},
  order: [],
  steps: [],
  jobs: {},
  todos: [],
  entries: [],
  streaming: null,
  cost: { usd: 0, turns: 0 },
  status: "idle",
  lastSeq: -1,
};

/** One published version as the server describes it, in an output event or the session's artifact list. */
export function outputVersion(d: any, at: number): OutputVersion {
  return {
    id: d.id,
    version: d.version,
    format: d.format,
    caption: d.caption ?? "",
    change: d.change ?? "",
    url: d.url,
    downloadUrl: d.download_url,
    source: d.source,
    bytes: d.bytes,
    previews: d.previews ?? null,
    at: d.at ?? at,
  };
}

/**
 * A streamed fragment is taken only when it continues exactly what the buffer holds: the next characters of the same
 * block, or the start of a new one. Anything else (a gap after a reconnect, a page opened mid-block) empties the
 * buffer, and the rest of that block is dropped by the same rule, until agent.text brings the whole text.
 */
function streamed(s: SessionState, d: { text: string; index: number; offset: number }): SessionState["streaming"] {
  const b = s.streaming;
  if (b && d.index === b.index && d.offset === b.block) return { ...b, text: b.text + d.text, block: b.block + d.text.length };
  if ((!b || d.index !== b.index) && d.offset === 0) return { text: b?.text ? `${b.text}\n\n${d.text}` : d.text, index: d.index, block: d.text.length };
  return null;
}

export function reduceSession(s: SessionState, e: WireEvent): SessionState {
  // a fragment is never logged, so it carries the id of the last logged event and never moves lastSeq
  if (e.type === "agent.delta") return s.status === "ended" ? s : { ...s, streaming: streamed(s, e.data) };
  if (e.seq <= s.lastSeq) return s;
  const n: SessionState = { ...s, lastSeq: e.seq };
  apply(n, e);
  return n;
}

export const reduceEvents = (events: WireEvent[], from: SessionState = initialSession) => events.reduce(reduceSession, from);

const TODO_STATUSES = new Set(["pending", "in_progress", "completed"]);
const isTodo = (t: any): t is Todo =>
  typeof t?.content === "string" && typeof t.activeForm === "string" && TODO_STATUSES.has(t.status);

/** Closes every step still open, as a stop or the session's end leaves them unfinished. */
function closeSteps(n: SessionState, at: number) {
  if (n.steps.some((st) => st.finishedAt === undefined))
    n.steps = n.steps.map((st) => (st.finishedAt === undefined ? { ...st, finishedAt: at, stopped: true } : st));
}

/** How the agent library begins the result of a call that a stop cut short. */
const CUT_SHORT = "The user doesn't want to proceed with this tool use.";
const cutShort = (text?: string) => !!text?.startsWith(CUT_SHORT);

/**
 * A call a stop cut short comes back as an error in the library's words, about permission prompts; it stopped, it did
 * not fail, and those words are not its output. A subagent cut short returns the same words, which are not its report.
 */
function markCutShort(n: SessionState) {
  if (n.steps.some((st) => st.isError && cutShort(st.text)))
    n.steps = n.steps.map((st) => (st.isError && cutShort(st.text) ? { ...st, stopped: true, isError: false, text: "" } : st));
  if (n.entries.some((en) => en.kind === "returned" && cutShort(en.text)))
    n.entries = n.entries.map((en) => (en.kind === "returned" && cutShort(en.text) ? { ...en, text: "", stopped: true } : en));
}

/** A quantum run still waiting or running when the session ends never reports again, so it did not finish. */
function closeJobs(n: SessionState) {
  const live = Object.values(n.jobs).filter((j) => j.state === "queued" || j.state === "running");
  if (live.length) n.jobs = { ...n.jobs, ...Object.fromEntries(live.map((j) => [j.id, { ...j, state: "failed" as const }])) };
}

const add = (n: SessionState, entry: Entry) => void (n.entries = [...n.entries, entry]);

function end(n: SessionState, at: number) {
  n.status = "ended";
  n.streaming = null;
  closeAll(n, at);
  markCutShort(n);
  closeSteps(n, at);
  closeJobs(n);
}

function apply(n: SessionState, e: WireEvent) {
  const d = e.data ?? {};
  switch (e.type) {
    case "session.started":
      n.meta = { at: e.at, budgetUsd: d.budget_usd, continuedFrom: d.continued_from ?? null };
      return;

    case "user.message":
      n.turns = [...n.turns, { text: d.text ?? "", files: d.files ?? [], at: e.at, items: [] }];
      add(n, { kind: "user", turn: n.turns.length - 1 });
      if (n.status !== "ended") n.status = "working";
      return;

    case "agent.text": {
      if (e.agent === ORCHESTRATOR) n.streaming = null;
      if (d.error) {
        add(n, { kind: "error", agent: e.agent, error: d.error, text: d.text ?? "" });
        return push(n, e.at, { kind: "error", agent: e.agent, error: d.error, text: d.text ?? "" });
      }
      const text: string = d.text ?? "";
      if (!text.trim()) return;
      add(n, e.agent === ORCHESTRATOR ? { kind: "text", text } : { kind: "subtext", agent: e.agent, text });
      if (e.agent !== ORCHESTRATOR && editGroup(n, (g) => ({ ...g, texts: [...g.texts, text] }))) return;
      return push(n, e.at, { kind: "text", agent: e.agent, text });
    }

    case "agent.delegated":
      add(n, { kind: "delegated", agent: d.subagent_type, description: d.description ?? "", at: e.at });
      editGroup(n, (g) => ({ ...g, finishedAt: e.at })); // a group never left open under a new one
      return push(n, e.at, { kind: "group", agent: d.subagent_type, description: d.description ?? "", steps: [], texts: [], startedAt: e.at });

    case "agent.returned":
      add(n, { kind: "returned", agent: d.subagent_type, text: d.text ?? "", at: e.at });
      // the report usually came already as the subagent's own text; it is shown once
      editGroup(n, (g) => ({ ...g, finishedAt: e.at, texts: g.texts.length || !d.text ? g.texts : [d.text] }));
      return;

    case "tool.started": {
      const { name, input } = d;
      n.streaming = null;
      n.steps = [...n.steps, { id: e.seq, name, agent: e.agent, input, startedAt: e.at }];
      if (name !== "todo_write") add(n, { kind: "step", id: e.seq });
      // the tool refuses a malformed list, so one is never shown
      else if (name === "todo_write" && Array.isArray(input?.todos) && input.todos.every(isTodo)) {
        if (!n.entries.some((en) => en.kind === "plan")) add(n, { kind: "plan" });
        n.todos = input.todos;
      }
      if (e.agent !== ORCHESTRATOR) editGroup(n, (g) => ({ ...g, steps: [...g.steps, { name, input, startedAt: e.at }] }));
      return;
    }

    case "tool.finished": {
      const done = { finishedAt: e.at, text: d.text ?? "", isError: !!d.is_error };
      const open = (st: { name: string; finishedAt?: number }) => st.name === d.name && st.finishedAt === undefined;
      // tool events carry no call id, so results are taken to come back in the order the calls went out
      const k = n.steps.findIndex((st) => st.agent === e.agent && open(st));
      if (k >= 0) n.steps = n.steps.map((st, i): Step => (i === k ? { ...st, ...done } : st));
      if (e.agent !== ORCHESTRATOR)
        editGroup(n, (g) => {
          const j = g.agent === e.agent ? g.steps.findIndex(open) : -1;
          return j < 0 ? g : { ...g, steps: g.steps.map((st, i) => (i === j ? { ...st, ...done } : st)) };
        });
      return;
    }

    case "output": {
      const title: string = d.title;
      const version = outputVersion(d, e.at);
      const known = n.outputs[title];
      n.outputs = { ...n.outputs, [title]: { title, type: d.type, versions: [...(known?.versions ?? []), version] } };
      if (!known) n.order = [...n.order, title];
      add(n, { kind: "output", title, version: d.version });
      return push(n, e.at, { kind: "artifact", artifact: title, counts: { version: d.version } });
    }

    case "fit":
      if (!n.fit) add(n, { kind: "fit" });
      n.fit = { verdict: d.verdict, core: d.core ?? "", reasons: d.reasons ?? [], sentence: d.sentence ?? "", at: e.at };
      return;

    case "quantum.job": {
      const known = n.jobs[d.job_id];
      const runningAt = known?.runningAt ?? (d.state === "running" ? e.at : undefined);
      const job: QJob = {
        id: d.job_id,
        state: d.state,
        backend: d.backend,
        emulator: d.emulator,
        atoms: d.atoms,
        shots: d.shots,
        weightsUsed: !!d.weights_used,
        elapsedS: d.elapsed_s ?? 0,
        expectedS: d.expected_s,
        replayed: !!d.replayed,
        ran: !!known?.ran || d.state === "running",
        waiting: !!d.waiting,
        ...(runningAt != null && { runningAt }),
        startedAt: known?.startedAt ?? e.at,
        updatedAt: e.at,
        ...(d.error != null && { error: d.error }),
        ...(d.result != null && { result: d.result }),
        ...(d.facts != null && { facts: d.facts }),
      };
      n.jobs = { ...n.jobs, [job.id]: job };
      if (!known) add(n, { kind: "job", id: job.id });
      return;
    }

    case "session.cost":
      n.cost = { usd: d.total_cost_usd ?? n.cost.usd, turns: d.num_turns ?? n.cost.turns };
      return;

    case "session.finished":
      n.streaming = null;
      if (d.stopped) {
        // a stopped turn leaves calls unanswered; a quantum run already submitted carries on and reports as before
        add(n, { kind: "stopped" });
        markCutShort(n);
        closeSteps(n, e.at);
        closeAll(n, e.at);
      }
      if (n.status !== "ended") n.status = "idle";
      return;

    case "session.error": {
      const errors = n.turns.at(-1)?.items.filter((i) => i.kind === "error") ?? [];
      const reason =
        d.subtype && d.subtype !== "success"
          ? d.subtype
          : (errors.at(-1) as { error: string } | undefined)?.error ?? (d.message ? "error" : "api_error");
      n.ended = reason;
      n.failed = true;
      end(n, e.at);
      if (n.turns.length) editTurn(n, e.at).ended = reason;
      return;
    }

    case "session.closed":
      n.ended = n.ended ?? d.reason;
      end(n, e.at);
      return;
  }
}
