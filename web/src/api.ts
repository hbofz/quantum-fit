// Calls to the workspace server. Each returns the server's own sentence when it refuses, or undefined.

export type Refusal = string | undefined;

/** The server's sentence, and the session it names when it refuses because one is already open. */
async function sentence(res: Response): Promise<{ detail: string; session?: string; discarded?: true }> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string")
      return {
        detail: body.detail,
        ...(typeof body.session === "string" && { session: body.session }),
        ...(body.discarded === true && { discarded: true as const }),
      };
  } catch {
    // not JSON: fall through to the generic sentence
  }
  return { detail: "The server did not accept this. Try again." };
}

/** Sends a request; a 401 outside the login goes to the login page. */
export async function call(
  url: string,
  init: RequestInit = {},
): Promise<{ ok: true; res: Response } | { ok: false; status: number; detail: string; session?: string; discarded?: true }> {
  let res: Response;
  try {
    res = await fetch(url, init);
  } catch {
    return { ok: false, status: 0, detail: "The server could not be reached. Check the connection and try again." };
  }
  if (res.ok) return { ok: true, res };
  if (res.status === 401 && url !== "/api/login" && url !== "/api/login/key") location.assign("/login");
  return { ok: false, status: res.status, ...(await sentence(res)) };
}

export const postJson = (url: string, body: unknown) =>
  call(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export async function getJson<T>(url: string): Promise<T | undefined> {
  const r = await call(url);
  return r.ok ? ((await r.res.json()) as T) : undefined;
}
