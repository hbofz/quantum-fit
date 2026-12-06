// The person's own Anthropic key, kept in this browser only. Storage can be blocked, and then there is no stored key.

const NAME = "qf.anthropic-key";

export function readKey(): string | undefined {
  try {
    return localStorage.getItem(NAME) ?? undefined;
  } catch {
    return undefined;
  }
}

/** True when the key reads back: a browser that blocks storage can drop it silently, without throwing. */
export function saveKey(key: string): boolean {
  try {
    localStorage.setItem(NAME, key.trim());
  } catch {
    // checked below
  }
  return readKey() === key.trim();
}

export function forgetKey(): void {
  try {
    localStorage.removeItem(NAME);
  } catch {
    // nothing was stored
  }
}

/**
 * Which field a key login refusal is about. The server's sentence names the access code when that is what it refused
 * (WRONG_CODE in qfit/web/app.py, "That access code is not right."); any other 401 is about the key.
 */
export const refusedField = (r?: { status: number; detail: string }) =>
  r?.status === 401 ? (/access code/.test(r.detail) ? "code" : "key") : undefined;

/** A stored key the server refused is forgotten, so the key field comes back. True when it was. */
export function forgetRefusedKey(r: { status: number; detail: string } | undefined, stored: string | undefined): boolean {
  if (!stored || refusedField(r) !== "key") return false;
  forgetKey();
  return true;
}

/** "sk-ant-…4f2c": enough to tell two keys apart, never enough to use one. */
export const keyHint = (key: string) => `sk-ant-…${key.slice(-4)}`;
