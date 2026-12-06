// Named points in a session's event list, so a test can look at the state at that moment.

export type RawEvent = { type: string; at: number; agent: string; data: any };

type Cut = (e: RawEvent, i: number, events: RawEvent[]) => boolean;

export const CUTS: Record<string, Cut> = {
  all: (_e, i, events) => i === events.length - 1,
  started: (e) => e.type === "session.started",
  asked: (e) => e.type === "user.message",
  "step-running": (e) => e.type === "tool.started" && e.data.name === "bash",
  // the reply streamed in, before its finished text arrives
  streaming: (e, i, events) => e.type === "agent.delta" && events[i + 1]?.type !== "agent.delta",
  "job-queued": (e) => e.type === "quantum.job" && e.data.state === "queued",
  "job-done": (e) => e.type === "quantum.job" && e.data.state === "done",
  // at work, with nothing published yet
  "before-output": (e) => e.type === "tool.started" && e.data.name === "publish",
  "first-output": (e) => e.type === "output",
  "job-running": (e) => e.type === "quantum.job" && e.data.state === "running",
};

/** The events up to and including the cut. */
export function applyCut(events: RawEvent[], name: string): RawEvent[] {
  const cut = CUTS[name];
  if (!cut) throw new Error(`There is no cut named ${name}.`);
  const end = events.findIndex(cut);
  if (end < 0) throw new Error(`The cut ${name} does not occur in this fixture.`);
  return events.slice(0, end + 1);
}
