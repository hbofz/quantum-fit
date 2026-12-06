import type { WireEvent } from "./types";

export type StreamStatus = "open" | "reconnecting" | "closed";

const CLOSED = 2; // EventSource.CLOSED

/**
 * Follows a session's event log. On a dropped connection the browser reconnects by itself and sends
 * Last-Event-ID, so the server resumes after the last event received. Returns a function that disconnects.
 */
export function connect(
  sessionId: string,
  onEvent: (e: WireEvent) => void,
  onStatus: (s: StreamStatus) => void,
): () => void {
  const es = new EventSource(`/api/sessions/${encodeURIComponent(sessionId)}/events`);
  es.onopen = () => onStatus("open");
  es.onerror = () => onStatus(es.readyState === CLOSED ? "closed" : "reconnecting");
  es.onmessage = (m) => {
    const e: WireEvent = { ...JSON.parse(m.data), seq: Number(m.lastEventId) };
    onEvent(e);
    if (e.type === "session.closed") {
      // a finished log never grows, and left open the browser would reconnect to it forever
      es.close();
      onStatus("closed");
    }
  };
  return () => es.close();
}
