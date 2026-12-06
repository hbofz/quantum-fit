import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { sessionActions, MAX_FILE_BYTES, sendFirst, startSession, uploadRefusal } from "../../src/session/actions";
import { closedRemembered, loadRecord, RECORD_RETRY_MS, rememberClosed, rememberSeen, seenRemembered } from "../../src/session/Shell";
import { reduceEvents } from "../../src/session/reduce";
import { QUANTUM_TAB, selectTabs } from "../../src/session/select";
import type { QuantumRecordData } from "../../src/session/types";

const RECORD: QuantumRecordData = JSON.parse(readFileSync(new URL("../fixtures/record-depots.json", import.meta.url), "utf8"));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a record request that throws is tried once more, then given up", async () => {
  vi.useFakeTimers();
  const found = vi.fn();
  const record = vi.fn().mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce(RECORD);
  await loadRecord(record, "q1", found);
  expect(found).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(RECORD_RETRY_MS);
  expect(record).toHaveBeenCalledTimes(2);
  expect(found).toHaveBeenCalledWith(RECORD);

  const never = vi.fn().mockResolvedValue(undefined);
  await loadRecord(never, "q2", found);
  await vi.advanceTimersByTimeAsync(RECORD_RETRY_MS * 3);
  expect(never).toHaveBeenCalledTimes(2);
  expect(found).toHaveBeenCalledTimes(1);
});

test("a closed workspace is remembered per session, and nothing breaks without storage", () => {
  const held = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => held.get(k) ?? null,
    setItem: (k: string, v: string) => void held.set(k, v),
    removeItem: (k: string) => void held.delete(k),
  });
  rememberClosed("s1", true);
  expect(closedRemembered("s1")).toBe(true);
  expect(closedRemembered("s2")).toBe(false);
  expect(closedRemembered(undefined)).toBe(false);
  rememberClosed("s1", false);
  expect(closedRemembered("s1")).toBe(false);

  vi.stubGlobal("sessionStorage", {
    getItem: () => {
      throw new DOMException("denied", "SecurityError");
    },
    setItem: () => {
      throw new DOMException("denied", "SecurityError");
    },
    removeItem: () => {
      throw new DOMException("denied", "SecurityError");
    },
  });
  expect(() => rememberClosed("s1", true)).not.toThrow();
  expect(closedRemembered("s1")).toBe(false);
});

test("what was looked at survives a reload, so only what never was stays new", () => {
  const held = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => held.get(k) ?? null,
    setItem: (k: string, v: string) => void held.set(k, v),
    removeItem: (k: string) => void held.delete(k),
  });
  const run = (id: string, seq: number) => ({
    type: "quantum.job",
    at: 200 + 100 * seq,
    agent: "orchestrator",
    seq,
    data: { job_id: id, state: "done", backend: "local", emulator: "QuTiP exact", atoms: 12, shots: 500, elapsed_s: 4, expected_s: [3, 90] },
  });
  const state = reduceEvents([run("q1", 0), run("q2", 1)]);
  const records = { q1: RECORD, q2: RECORD };
  const unseen = (opened: number, seen: Record<string, number>) => selectTabs(state, records, seen, opened).tabs.map((tab) => tab.unseen);

  // opened at 100, the runs finished at 200 and 300, the Quantum tab looked at when only the first had
  rememberSeen("s1", 100, { [QUANTUM_TAB]: 200 });
  const back = seenRemembered("s1");
  expect(back).toEqual({ opened: 100, seen: { [QUANTUM_TAB]: 200 } });
  expect(unseen(back.opened!, back.seen)).toEqual([true]);
  expect(unseen(back.opened!, { [QUANTUM_TAB]: 300 })).toEqual([false]);
  expect(seenRemembered("s2")).toEqual({ seen: {} });
  expect(seenRemembered(undefined)).toEqual({ seen: {} });

  held.set("workspace-seen:s3", "not json");
  expect(seenRemembered("s3")).toEqual({ seen: {} });

  vi.stubGlobal("sessionStorage", {
    getItem: () => {
      throw new DOMException("denied", "SecurityError");
    },
    setItem: () => {
      throw new DOMException("denied", "SecurityError");
    },
  });
  expect(() => rememberSeen("s1", 100, {})).not.toThrow();
  expect(seenRemembered("s1")).toEqual({ seen: {} });
});

const sized = (name: string, size: number) => new File([new Uint8Array(size)], name);
const TOO_LARGE = "Each file can be at most 25 MB.";

test("a file over 25 MB is refused before anything is sent", async () => {
  expect(MAX_FILE_BYTES).toBe(25 * 1024 * 1024);
  const big = sized("big.csv", MAX_FILE_BYTES + 1);
  expect(uploadRefusal([sized("a.csv", 3), big])).toBe(TOO_LARGE);
  expect(uploadRefusal([sized("exact.csv", MAX_FILE_BYTES)])).toBeUndefined();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  expect(await sessionActions("s").send("Read this", [big])).toBe(TOO_LARGE);
  expect(fetch).not.toHaveBeenCalled();
});

test("more than 5 files are refused before anything is sent", async () => {
  const files = (n: number) => Array.from({ length: n }, (_, i) => sized(`${i}.csv`, 3));
  expect(uploadRefusal(files(6))).toBe("Attach at most 5 files to one message.");
  expect(uploadRefusal(files(5))).toBeUndefined();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  expect(await sessionActions("s").send("Read these", files(6))).toBe("Attach at most 5 files to one message.");
  expect(fetch).not.toHaveBeenCalled();
});

test("a session start declares the files the first message will carry", async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ id: "s1" }), { status: 201 }));
  vi.stubGlobal("fetch", fetch);
  expect(await startSession(undefined, [sized("costs.csv", 5)])).toEqual({ id: "s1" });
  const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("/api/sessions");
  expect(JSON.parse(init.body as string)).toEqual({ mode: "live", files: [{ name: "costs.csv", bytes: 5 }] });
});

test("a refused first message is discarded only when the server says it removed the session", async () => {
  vi.stubGlobal("location", { assign: vi.fn() });
  const answers: [number, object, boolean][] = [
    [413, { discarded: true }, true],
    [415, { discarded: true }, true],
    [415, {}, false], // an older server keeps the session
    [413, { discarded: false }, false],
    [401, {}, false],
    [500, {}, false],
  ];
  for (const [status, extra, discarded] of answers) {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "No.", ...extra }), { status })));
    expect(await sendFirst("s", "Here", [sized("a.csv", 1)])).toEqual({ refusal: "No.", discarded });
  }
  vi.stubGlobal("fetch", vi.fn(async () => {
    throw new TypeError("Failed to fetch");
  }));
  expect((await sendFirst("s", "Here", [])).discarded).toBe(false);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 202 })));
  expect(await sendFirst("s", "Here", [])).toEqual({ discarded: false });
});
