import { afterEach, expect, test, vi } from "vitest";
import { connect } from "../../src/state/stream";
import type { WireEvent } from "../../src/state/types";

class FakeEventSource {
  static last: FakeEventSource;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string; lastEventId: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn(() => {
    this.readyState = 2;
  });
  constructor(public url: string) {
    FakeEventSource.last = this;
  }
  emit(seq: number, e: Omit<WireEvent, "seq">) {
    this.onmessage?.({ data: JSON.stringify(e), lastEventId: String(seq) });
  }
}

afterEach(() => vi.unstubAllGlobals());

test("stream closes on session.closed", () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  const events: WireEvent[] = [];
  const statuses: string[] = [];
  connect("abc", (e) => events.push(e), (s) => statuses.push(s));
  const es = FakeEventSource.last;
  expect(es.url).toBe("/api/sessions/abc/events");

  es.readyState = 1;
  es.onopen?.();
  es.emit(0, { type: "session.started", at: 1, agent: "web", data: {} });
  es.readyState = 0;
  es.onerror?.();
  es.readyState = 1;
  es.onopen?.();
  es.emit(7, { type: "session.closed", at: 2, agent: "web", data: { reason: "replay finished" } });

  expect(events.map((e) => [e.seq, e.type])).toEqual([
    [0, "session.started"],
    [7, "session.closed"],
  ]);
  expect(statuses).toEqual(["open", "reconnecting", "open", "closed"]);
  expect(es.close).toHaveBeenCalledTimes(1);
});

test("a refused stream reports closed, and the disposer closes it", () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  const statuses: string[] = [];
  const stop = connect("abc", () => {}, (s) => statuses.push(s));
  const es = FakeEventSource.last;
  es.readyState = 2;
  es.onerror?.();
  expect(statuses).toEqual(["closed"]);
  stop();
  expect(es.close).toHaveBeenCalledTimes(1);
});
