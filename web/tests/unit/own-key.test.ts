import { afterEach, beforeEach, expect, test, vi } from "vitest";
import * as copy from "../../src/copy";
import { startSession } from "../../src/session/actions";
import { initialSession } from "../../src/session/reduce";
import { selectComposer } from "../../src/session/select";
import { forgetKey, forgetRefusedKey, keyHint, readKey, saveKey } from "../../src/ownKey";

const BILLING =
  "Your Anthropic balance has run out, or your monthly spend limit is reached. Add credit or raise the limit in the Anthropic console, then continue in a new session.";
const RATE =
  "Anthropic asked Quantum Fit to slow down, or your account reached its monthly spend cap. New accounts start with lower limits that rise as you use them. Wait a minute and continue in a new session; if it happens again, check your limits in the Anthropic console.";
const OTHER = "Anthropic stopped this turn. Check your balance and limits in the Anthropic console, then continue in a new session.";

beforeEach(() => {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  });
});
afterEach(() => void vi.unstubAllGlobals());

test("the key is kept trimmed, forgotten, and read as missing when storage is blocked", () => {
  saveKey("  sk-ant-abc1234\n");
  expect(readKey()).toBe("sk-ant-abc1234");
  forgetKey();
  expect(readKey()).toBeUndefined();
  vi.stubGlobal("localStorage", {
    getItem: () => {
      throw new Error("blocked");
    },
  });
  expect(readKey()).toBeUndefined();
});

test("a save that does not read back reports false, whether storage throws or drops it", () => {
  expect(saveKey(" sk-ant-abc1234 ")).toBe(true);
  forgetKey();
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => {
      throw new Error("blocked");
    },
  });
  expect(saveKey("sk-ant-abc1234")).toBe(false);
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => {} });
  expect(saveKey("sk-ant-abc1234")).toBe(false);
});

test("a stored key is forgotten only when the login refused the key", () => {
  const KEY = { status: 401, detail: "That key didn't work. Check that you copied all of it, from sk-ant to the last character." };
  const CODE = { status: 401, detail: "That access code is not right." };
  saveKey("sk-ant-abc1234");
  expect(forgetRefusedKey(CODE, "sk-ant-abc1234")).toBe(false);
  expect(forgetRefusedKey({ status: 429, detail: "Too many tries." }, "sk-ant-abc1234")).toBe(false);
  expect(forgetRefusedKey(KEY, undefined)).toBe(false);
  expect(readKey()).toBe("sk-ant-abc1234");
  expect(forgetRefusedKey(KEY, "sk-ant-abc1234")).toBe(true);
  expect(readKey()).toBeUndefined();
});

test("a session start carries the stored key only for a person signed in with their own key", async () => {
  saveKey("sk-ant-abc1234");
  const fetch = vi.fn(async () => new Response(JSON.stringify({ id: "s1" }), { status: 201 }));
  vi.stubGlobal("fetch", fetch);
  await startSession(undefined, [], false);
  await startSession(undefined, [], true);
  const sent = fetch.mock.calls.map((c) => (c as unknown as [string, RequestInit])[1].headers as Record<string, string>);
  expect(sent[0]["X-Anthropic-Key"]).toBeUndefined();
  expect(sent[1]["X-Anthropic-Key"]).toBe("sk-ant-abc1234");
});

test("the key hint shows only the prefix and the last four characters", () => {
  expect(keyHint("sk-ant-api03-xyz4f2c")).toBe("sk-ant-…4f2c");
});

test("an own-key session explains key errors plainly; the demo keeps its sentences", () => {
  const g = copy.site;
  const whole = ({ lead, rest }: { lead: string; rest: string }) => `${lead} ${rest}`;
  expect(g.endedSentence("billing_error", true)).toBe(BILLING);
  expect(whole(g.notice.turnError("rate_limit", true))).toBe(RATE);
  expect(whole(g.notice.turnError("account_on_hold", true))).toBe(OTHER);
  expect(g.endedSentence("idle", true)).toBe("This session closed after a long time without activity.");
  expect(selectComposer({ ...initialSession, ownKey: true, status: "ended", ended: "billing_error" }).disabled).toBe(BILLING);

  expect(g.endedSentence("billing_error", false)).toBe("This session has ended.");
  expect(g.endedSentence("rate_limit")).toBe("The model service was busy, so this session stopped.");
  expect(g.notice.turnError("rate_limit", false)).toEqual({
    lead: "The model service did not answer this turn.",
    rest: "The model service is busy. Send your message again to carry on.",
  });
  expect(whole(g.notice.turnError("account_on_hold"))).toBe("The model service did not answer this turn. Account on hold. Send your message again to carry on.");
});
