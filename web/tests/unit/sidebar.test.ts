import { expect, test } from "vitest";
import { date, time } from "../../src/format";
import { initialSession } from "../../src/session/reduce";
import { groupByDay, historyLoader, PAGE, REQUEST_MAX, sessionLine, withOwnRow, type Past } from "../../src/session/Sidebar";
import type { SessionState, QJob } from "../../src/session/types";

const local = (d: number, h: number, m = 0) => new Date(2026, 10, d, h, m).getTime() / 1000;
const past = (id: string, started_at: number, more: Partial<Past> = {}): Past => ({ id, title: id, started_at, closed: true, outputs: 0, ...more });

test("groupByDay groups by local calendar day: Today, Yesterday, then dates", () => {
  const now = new Date(2026, 10, 15, 10).getTime() / 1000;
  const sessions = [past("a", local(15, 9)), past("b", local(15, 0, 5)), past("c", local(14, 23, 55)), past("d", local(13, 12))];
  const groups = groupByDay(sessions, now);
  expect(groups.map((g) => g.label)).toEqual(["Today", "Yesterday", date(local(13, 12))]);
  expect(date(local(13, 12))).toBe("13 Nov 2026");
  expect(groups.map((g) => g.sessions.map((p) => p.id))).toEqual([["a", "b"], ["c"], ["d"]]);
});

test("sessionLine gives the verdict's shape and words with the time", () => {
  const at = local(15, 10, 7);
  expect(sessionLine(past("a", at, { verdict: "fits" }))).toEqual({ shape: "filled", text: `Fits, ${time(at)}`, live: false });
  expect(sessionLine(past("a", at, { verdict: "partly_fits" }))).toEqual({ shape: "half", text: `Partly fits, ${time(at)}`, live: false });
  expect(sessionLine(past("a", at, { verdict: "does_not_fit" }))).toEqual({ shape: "hollow", text: `Does not fit, ${time(at)}`, live: false });
  expect(time(at)).toBe("10:07");
});

test("sessionLine says what a running session is doing", () => {
  const at = local(15, 10);
  expect(sessionLine(past("a", at, { status: "running", run: 3, verdict: "fits" }))).toEqual({ text: "Running, quantum run 3", live: true });
  expect(sessionLine(past("a", at, { status: "running", run: null }))).toEqual({ text: "Working", live: true });
  // an open session that is not working reads as a finished one
  expect(sessionLine(past("a", at, { status: "open", run: null, verdict: "fits" })).text).toBe(`Fits, ${time(at)}`);
});

test("a history row from the running server shows its time alone", () => {
  const at = local(15, 10);
  const row = { id: "a", title: "Depots", started_at: at, closed: true, outputs: 2 };
  const line = sessionLine(row);
  expect(line.text).toBe(time(at));
  expect(line.shape).toBeUndefined();
  expect(line.live).toBe(false);
});

/** A history route over `rows` that answers each request only when told to, so answers can come back out of order. */
function slowServer(rows: () => Past[]) {
  const asked: { url: string; answer: () => void }[] = [];
  const get = (url: string) =>
    new Promise<Past[]>((done) => {
      const limit = Number(new URL(url, "http://x").searchParams.get("limit"));
      asked.push({ url, answer: () => done(rows().slice(0, limit)) });
    });
  return { get, asked };
}

const many = (n: number, from = 0) => Array.from({ length: n }, (_, i) => past(`s${from + i}`, 1000 - from - i));

test("an answer to an older request is dropped when it arrives last", async () => {
  const server = slowServer(() => many(50));
  const shown: string[][] = [];
  const loader = historyLoader(server.get, (sessions) => shown.push(sessions.map((p) => p.id)));
  const first = loader.load();
  const more = loader.more();
  server.asked[1].answer();
  await more;
  server.asked[0].answer();
  await first;
  expect(shown).toHaveLength(1);
  expect(shown[0]).toHaveLength(2 * PAGE);
});

test("a session added between pages is shown once and none is skipped", async () => {
  let rows = many(30);
  const server = slowServer(() => rows);
  let shown: Past[] = [];
  let more = false;
  const loader = historyLoader(server.get, (sessions, m) => ((shown = sessions), (more = m)));
  const first = loader.load();
  server.asked[0].answer();
  await first;
  expect(shown.map((p) => p.id)).toEqual(many(PAGE).map((p) => p.id));
  expect(more).toBe(true);
  expect(server.asked[0].url).toBe(`/api/history?offset=0&limit=${PAGE + 1}`);
  rows = [past("new", 2000), ...rows];
  const next = loader.more();
  server.asked[1].answer();
  await next;
  const ids = shown.map((p) => p.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(ids).toEqual(rows.map((p) => p.id));
  expect(more).toBe(false);
});

test("the running server's at most 20 rows show with no Show more", async () => {
  const shown: [number, boolean][] = [];
  await historyLoader(async () => many(20), (sessions, more) => shown.push([sessions.length, more])).load();
  expect(shown).toEqual([[20, false]]);
});

test("Show more reaches sessions past what the server gives in one request", async () => {
  const rows = many(REQUEST_MAX + 50);
  const asked: string[] = [];
  const get = async (url: string) => {
    asked.push(url);
    const q = new URL(url, "http://x").searchParams;
    const offset = Number(q.get("offset"));
    return rows.slice(offset, offset + Math.min(Number(q.get("limit")), REQUEST_MAX));
  };
  let shown: Past[] = [];
  let more = true;
  const loader = historyLoader(get, (sessions, m) => ((shown = sessions), (more = m)));
  while (more) await loader.more();
  expect(shown.map((p) => p.id)).toEqual(rows.map((p) => p.id));
  expect(asked.at(-1)).toMatch(new RegExp(`^/api/history\\?offset=${REQUEST_MAX}&`));
});

test("the open session's own row follows the page, whatever the server last said", () => {
  const rows = [past("me", 100, { status: "running", run: null, verdict: null }), past("other", 50, { status: "running", run: 1 })];
  const job = (id: string, state: QJob["state"]) => ({ id, state }) as QJob;
  const fit = { verdict: "fits" } as SessionState["fit"];
  const at = (state: Partial<SessionState>) => withOwnRow(rows, "me", { ...initialSession, lastSeq: 5, ...state });
  // the turn ended before the server cleared busy: the row reads as the header does
  expect(at({ status: "idle", fit })[0]).toMatchObject({ status: "open", run: null, verdict: "fits" });
  expect(at({ status: "working" })[0]).toMatchObject({ status: "running", run: null });
  // a run outliving the turn keeps the row running, with the newest live run's number
  expect(at({ status: "idle", jobs: { q1: job("q1", "done"), q2: job("q2", "queued") } })[0]).toMatchObject({ status: "running", run: 2 });
  expect(at({ status: "ended", jobs: { q2: job("q2", "running") } })[0]).toMatchObject({ status: "ended", run: null });
  // other rows, and a page still waiting for its first event, keep what the server said
  expect(at({ status: "idle" })[1]).toBe(rows[1]);
  expect(withOwnRow(rows, "me", initialSession)).toBe(rows);
});
