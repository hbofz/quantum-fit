// The state a session's event stream folds into.

import type { Turn } from "../state/types";

export type OutputType = "chart" | "map" | "table" | "document" | "file" | "image" | "html";

export type OutputVersion = {
  id: string;
  version: number;
  format: string;
  caption: string;
  /** What this version changed, in the agent's words; empty for a first version or an older session. */
  change: string;
  url: string;
  downloadUrl: string;
  /** The /workspace/outputs path it was published from. */
  source: string;
  bytes: number;
  /**
   * Page images for a file with how many pages it has, the address of its sheets, or the address of its text and
   * whether that text is only the file's start.
   */
  previews: { pages?: string[]; total_pages?: number; sheets?: string; text?: string; cut?: boolean } | null;
  at: number;
};

/** Every version published under one title. */
export type Output = { title: string; type: OutputType; versions: OutputVersion[] };

export type Step = {
  /** The seq of its tool.started. */
  id: number;
  name: string;
  agent: string;
  input: any;
  startedAt: number;
  finishedAt?: number;
  text?: string;
  isError?: boolean;
  /** Closed by a stop or the session's end before its result came back. */
  stopped?: boolean;
};

export type QJob = {
  id: string;
  state: "queued" | "running" | "done" | "failed";
  backend: "local" | "cloud";
  emulator: string;
  atoms: number;
  shots: number;
  weightsUsed: boolean;
  elapsedS: number;
  expectedS: [number, number];
  replayed: boolean;
  /** Reported running at least once. */
  ran: boolean;
  /** Queued behind another session's run on this server. */
  waiting: boolean;
  /** When it was first reported running. */
  runningAt?: number;
  startedAt: number;
  /** When the last report came, so the elapsed time can count on from it. */
  updatedAt: number;
  error?: string;
  result?: { path: string; best_nodes: string[]; best_weight: number };
  facts?: { statements: string[]; mismatches: number; fresnel_check: string[]; embedding: string };
};

export type Fit = {
  verdict: "fits" | "partly_fits" | "does_not_fit";
  core: string;
  reasons: string[];
  sentence: string;
  at: number;
};

export type Todo = { content: string; status: "pending" | "in_progress" | "completed"; activeForm: string };

/** One thing the conversation shows, in the order it happened. */
export type Entry =
  | { kind: "user"; turn: number }
  | { kind: "text"; text: string }
  | { kind: "subtext"; agent: string; text: string }
  | { kind: "error"; agent: string; error: string; text: string }
  /** A tool call other than the plan's own updates, by its step id. */
  | { kind: "step"; id: number }
  | { kind: "delegated"; agent: string; description: string; at: number }
  /** `stopped` when a stop cut the subagent short, and `text` is then empty. */
  | { kind: "returned"; agent: string; text: string; at: number; stopped?: boolean }
  | { kind: "output"; title: string; version: number }
  | { kind: "plan" }
  | { kind: "fit" }
  | { kind: "job"; id: string }
  | { kind: "stopped" };

export type SessionState = {
  meta?: { at: number; budgetUsd: number; continuedFrom: string | null };
  turns: Turn[];
  /** By title. */
  outputs: Record<string, Output>;
  /** Titles in the order they were first published. */
  order: string[];
  steps: Step[];
  jobs: Record<string, QJob>;
  fit?: Fit;
  todos: Todo[];
  entries: Entry[];
  /** The orchestrator's reply as it streams in; `block` counts the characters of the current block received. */
  streaming: { text: string; index: number; block: number } | null;
  cost: { usd: number; turns: number };
  status: "idle" | "working" | "ended";
  ended?: string;
  /** Set when the session ended on session.error. */
  failed?: boolean;
  lastSeq: number;
  /** Set for a person on their own Anthropic key, from /api/config; the service's refusals are then said as key errors. */
  ownKey?: boolean;
};

/** A quantum run's record, as the session's record route serves it. */
export type QuantumRecordData = {
  job_id: string;
  backend: "local" | "cloud";
  emulator: string;
  approximate?: boolean | null;
  settings?: { max_bond_dim?: number; precision?: number; dt?: number } | null;
  batch_id: string | null;
  atoms: number;
  shots: number;
  timings: { queued_s: number | null; ran_s: number | null; seconds: number };
  replayed: boolean;
  facts: {
    weights_in_problem: boolean;
    weights_used_in_quantum_run: boolean;
    statements: string[];
    mismatches: number;
    embedding: string;
  };
  record: {
    items: { atom: number; id: string; label: string; weight: number | null }[];
    weight_label: string | null;
    conflicts: {
      pairs: [string, string][];
      radius: number | null;
      geographic: boolean;
      /** (x, y), or (lat, lon) when geographic; null for a problem given as edges. */
      coords: Record<string, [number, number]> | null;
    };
    register: {
      atoms_um: [number, number][];
      method: string;
      blockade_um: number;
      scale_um_per_unit: number | null;
      unit: "km" | null;
      mismatched: { a: string; b: string; conflict: boolean; blockaded: boolean; distance: number | null; distance_um: number }[];
    };
    pulse: {
      duration_ns: number;
      amplitude: number[];
      detuning: number[];
      local_depth: number | null;
      local_weights: number[] | null;
    };
    readings: {
      rows: { bits: string; count: number; chosen: string[]; kept: boolean; closed: string[]; items: string[]; score: number }[];
      shots: number;
      feasible: number;
      best: { items: string[]; score: number; count: number };
      random_best: number;
      random_shots: number;
    };
  };
};
