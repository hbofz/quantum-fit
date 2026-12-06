// The event wire shape and the conversation the reducer folds it into.

/** One AgentEvent as the browser receives it; `seq` is its index in the session's event log. */
export type WireEvent = { seq: number; type: string; at: number; agent: string; data: any };

export type ToolStep = {
  name: string;
  input: unknown;
  startedAt: number;
  finishedAt?: number;
  text?: string;
  isError?: boolean;
  error?: string;
};

export type GroupItem = {
  kind: "group";
  agent: string;
  description: string;
  steps: ToolStep[];
  texts: string[];
  startedAt: number;
  finishedAt?: number;
};

export type Item =
  | { kind: "text"; agent: string; text: string }
  | { kind: "error"; agent: string; error: string; text: string }
  | GroupItem
  | {
      kind: "artifact";
      artifact: string;
      /** The numbers its line states, as they were when it arrived. */
      counts: Record<string, number>;
      /** A later artifact of the same kind replaced it, or a rebuild dropped it. */
      superseded?: boolean;
    };

export type Turn = {
  text: string;
  files: string[];
  at: number;
  items: Item[];
  /** Set when the turn ended on session.error: the reason. */
  ended?: string;
};
