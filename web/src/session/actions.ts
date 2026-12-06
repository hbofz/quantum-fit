// The server calls a session makes.

import { call, getJson, postJson, type Refusal } from "../api";
import * as copy from "../copy";
import { forgetKey, readKey } from "../ownKey";
import type { OutputVersion, QuantumRecordData } from "./types";

/** The files the person brought and the files the agent made, as the session's file listing gives them. */
export type FilesListing = {
  inputs: { name: string; bytes: number }[];
  outputs: { path: string; bytes: number }[];
  work: { path: string; bytes: number }[];
};

/** What the server can show of a file the person attached: its format, size, download and preview, if one was made. */
export type InputPreview = Pick<OutputVersion, "format" | "bytes" | "downloadUrl" | "previews">;

export type SessionActions = {
  send: (text: string, files: File[]) => Promise<Refusal>;
  end: () => Promise<Refusal>;
  files: () => Promise<FilesListing | undefined>;
  /** Starts a live session seeded from this one and moves to it. */
  continueSession: () => Promise<Refusal>;
  /** Interrupts the running turn; the server can take up to a minute to answer. */
  stop: () => Promise<Refusal>;
  /** A quantum run's record, or undefined when the server has none to give. */
  record: (jobId: string) => Promise<QuantumRecordData | undefined>;
  /** The preview of an attached file, made on the server if need be; undefined when there is no such file. */
  preview: (name: string) => Promise<InputPreview | undefined>;
};

export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_FILES = 5;

/** The server's sentence for files it would refuse by count or size, said before anything is sent. */
export function uploadRefusal(files: File[]): string | undefined {
  if (files.length > MAX_FILES) return copy.site.tooManyFiles;
  return files.some((f) => f.size > MAX_FILE_BYTES) ? copy.site.fileTooLarge : undefined;
}

/**
 * Starts a live session, continuing from an earlier one when given, and declares the files its first message will
 * carry so the server can refuse them before the session exists; the new session's id, or the server's refusal. A
 * person on their own key sends it with each new session, since the server never stores it.
 */
export async function startSession(continueFrom?: string, files: File[] = [], ownKey = false): Promise<{ id: string } | { refusal: string }> {
  const declared = files.map((f) => ({ name: f.name, bytes: f.size }));
  const body = { mode: "live", ...(continueFrom ? { continue_from: continueFrom } : {}), files: declared };
  const key = ownKey ? readKey() : undefined;
  const headers = { "Content-Type": "application/json", ...(key ? { "X-Anthropic-Key": key } : {}) };
  const r = await call("/api/sessions", { method: "POST", headers, body: JSON.stringify(body) });
  if (!r.ok) return { refusal: r.detail };
  return { id: (await r.res.json()).id };
}

/**
 * Sends a new session's first message. When the server refuses it, it says whether it removed the session with it, so
 * the next try starts a new one; a server that does not say kept the session, and the next try uses it again.
 */
export async function sendFirst(id: string, text: string, files: File[]): Promise<{ refusal?: string; discarded: boolean }> {
  const form = new FormData();
  form.append("text", text);
  for (const f of files) form.append("files", f);
  const r = await call(`/api/sessions/${encodeURIComponent(id)}/messages`, { method: "POST", body: form });
  if (r.ok) return { discarded: false };
  return { refusal: r.detail, discarded: r.discarded === true };
}

export const sessionUrl = (id: string) => `/s/${encodeURIComponent(id)}`;

/** Forgets the person's key in this browser, ends the sign in and goes to the login page. */
export async function signOut() {
  forgetKey();
  await postJson("/api/logout", {});
  location.assign("/login");
}

export function sessionActions(id: string, ownKey = false): SessionActions {
  const base = `/api/sessions/${encodeURIComponent(id)}`;
  return {
    send: async (text, files) => {
      const refused = uploadRefusal(files);
      if (refused) return refused;
      const form = new FormData();
      form.append("text", text);
      for (const f of files) form.append("files", f);
      const r = await call(`${base}/messages`, { method: "POST", body: form });
      return r.ok ? undefined : r.detail;
    },
    end: async () => {
      const r = await call(`${base}/close`, { method: "POST" });
      return r.ok ? undefined : r.detail;
    },
    files: () => getJson<FilesListing>(`${base}/files`),
    stop: async () => {
      const r = await postJson(`${base}/stop`, {});
      return r.ok ? undefined : r.detail;
    },
    record: (jobId) => getJson<QuantumRecordData>(`${base}/quantum/${encodeURIComponent(jobId)}`),
    preview: (name) => getJson<InputPreview>(`${base}/inputs/${encodeURIComponent(name)}/preview`),
    continueSession: async () => {
      const r = await startSession(id, [], ownKey);
      if ("refusal" in r) return r.refusal;
      location.assign(sessionUrl(r.id));
    },
  };
}
