import { useEffect, useState } from "react";
import { getJson } from "../api";
import * as copy from "../copy";
import { date, time } from "../format";
import { Close, PanelClose, Plus } from "../ui/glyphs";
import { keyHint, readKey } from "../ownKey";
import { sessionUrl, signOut } from "./actions";
import { useSheetFocus } from "./focus";
import { runNumber, verdictShape } from "./select";
import s from "./Sidebar.module.css";
import type { Fit, SessionState } from "./types";
import { VerdictMark } from "./VerdictMark";

const t = copy.site.sidebar;

/** A past session as /api/history lists it. A server started before the sidebar existed sends no verdict, status or run. */
export type Past = {
  id: string;
  title: string;
  started_at: number;
  closed: boolean;
  outputs: number;
  verdict?: Fit["verdict"] | null;
  status?: "running" | "open" | "ended";
  run?: number | null;
};

export type History = { sessions: Past[]; more: boolean; onMore: () => void };

export const PAGE = 20;

/** The most sessions the server gives for one request; a longer list is asked for in pieces of this size. */
export const REQUEST_MAX = 1000;

/**
 * Loads the site's newest sessions: `load` asks again for as many as are shown, `more` for a page more. Each load
 * asks for the whole list from the newest, one more than it shows to tell whether there are more, so a list that
 * changed between requests is never shown with a session twice or one skipped; an answer to any load but the latest
 * is dropped. A list longer than the server gives at once is asked for piece by piece, each from where the last ended.
 */
export function historyLoader(get: (url: string) => Promise<Past[] | undefined>, show: (sessions: Past[], more: boolean) => void) {
  let latest = 0;
  let shown = PAGE;
  const load = async () => {
    const mine = ++latest;
    const count = shown;
    const got: Past[] = [];
    while (got.length <= count) {
      const limit = Math.min(REQUEST_MAX, count + 1 - got.length);
      const piece = await get(`/api/history?offset=${got.length}&limit=${limit}`);
      if (!piece || mine !== latest) return;
      got.push(...piece);
      if (piece.length < limit) break;
    }
    // a session started between two pieces pushes one already listed into the next
    const unique = [...new Map(got.map((p) => [p.id, p])).values()];
    show(unique.slice(0, count), unique.length > count);
  };
  return {
    load,
    more: () => {
      shown += PAGE;
      return load();
    },
  };
}

/** The site's sessions; a change of `refresh` asks for the sessions again, keeping the pages shown. */
export function useHistory(refresh?: unknown): History {
  const [sessions, setSessions] = useState<Past[]>([]);
  const [more, setMore] = useState(false);
  const [loader] = useState(() =>
    historyLoader(getJson, (sessions, more) => {
      setSessions(sessions);
      setMore(more);
    }),
  );
  useEffect(() => void loader.load(), [refresh]);
  return { sessions, more, onMore: () => void loader.more() };
}

const dayKey = (at: number) => new Date(at * 1000).toDateString();

/** The sessions under one heading per local calendar day: "Today", "Yesterday", then the date. */
export function groupByDay(sessions: Past[], now: number): { label: string; sessions: Past[] }[] {
  const yesterday = new Date(now * 1000);
  yesterday.setDate(yesterday.getDate() - 1);
  const names: Record<string, string> = { [dayKey(now)]: t.today, [yesterday.toDateString()]: t.yesterday };
  const groups = new Map<string, Past[]>();
  for (const p of sessions) {
    const label = names[dayKey(p.started_at)] ?? date(p.started_at);
    groups.set(label, [...(groups.get(label) ?? []), p]);
  }
  return [...groups].map(([label, sessions]) => ({ label, sessions }));
}

/** A session's second line: what it is doing while it runs, else its verdict and time, else its time alone. */
export function sessionLine(p: Past): { shape?: "filled" | "half" | "hollow"; text: string; live: boolean } {
  if (p.status === "running") return { text: p.run != null ? t.runningRun(p.run) : t.working, live: true };
  if (p.verdict) return { shape: verdictShape(p.verdict), text: `${t.verdicts[p.verdict]}, ${time(p.started_at)}`, live: false };
  return { text: time(p.started_at), live: false };
}

/**
 * The sessions with the open session's own row as the page has it, so the row always agrees with the header: running
 * while the agent works or a quantum run is queued or running, with the newest such run's number, and the last verdict.
 */
export function withOwnRow(sessions: Past[], id: string | undefined, state: SessionState): Past[] {
  if (state.lastSeq < 0) return sessions;
  const job = Object.values(state.jobs).findLast((j) => j.state === "queued" || j.state === "running");
  const status = state.status === "ended" ? "ended" : job || state.status === "working" ? "running" : "open";
  const own = { status, run: status === "running" && job ? Number(runNumber(job.id)) : null, verdict: state.fit?.verdict ?? null } as const;
  return sessions.map((p) => (p.id === id ? { ...p, ...own } : p));
}

const WIDE = "(min-width: 1440px)";
const HIDDEN = "sidebar-hidden";

/**
 * Whether the sidebar is docked: at 1440 px and wider, unless the viewer hid it, which this browser remembers. Also
 * whether the page is that wide, since below it the sidebar is a sheet.
 */
export function useSidebarDocked(): [boolean, () => void, boolean] {
  const [wide, setWide] = useState(() => matchMedia(WIDE).matches);
  const [hidden, setHidden] = useState(() => {
    try {
      return localStorage.getItem(HIDDEN) === "1";
    } catch {
      return false;
    }
  });
  useEffect(() => {
    const query = matchMedia(WIDE);
    const update = () => setWide(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  const toggle = () => {
    setHidden(!hidden);
    try {
      if (hidden) localStorage.removeItem(HIDDEN);
      else localStorage.setItem(HIDDEN, "1");
    } catch {
      // without storage the choice lasts until the page reloads
    }
  };
  return [wide && !hidden, toggle, wide];
}

/** Whose key the sessions run on, with a way to sign out. */
export function KeyFoot() {
  const key = readKey();
  return (
    <div className={`${s.key} t-caption`}>
      <strong className={s.keyTitle}>{t.yourKey}</strong>
      <span className={s.keyRow}>
        <span className="num">{key ? keyHint(key) : null}</span>
        <button type="button" className={s.signOut} onClick={() => void signOut()}>
          {t.signOut}
        </button>
      </span>
    </div>
  );
}

type Props = History & { current?: string; now: number; mode: "dock" | "sheet" | "inline"; open: boolean; onClose: () => void; ownKey?: boolean };

/**
 * The site's sessions by day, newest first, with New session above them and the spend below: docked on the left of a
 * wide page, a sheet below that, or on the home page only the list, inline under its other sections. A person on their
 * own Anthropic key sees its hint at the foot, with a way to sign out.
 */
export function Sidebar({ sessions, more, onMore, current, now, mode, open, onClose, ownKey }: Props) {
  const sheet = mode === "sheet";
  const focus = useSheetFocus<HTMLDivElement>(sheet && open);
  useEffect(() => {
    if (!sheet || !open) return;
    // caught before the page's own Escape, which would close a sheet underneath
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      e.preventDefault();
      onClose();
    };
    addEventListener("keydown", key, true);
    return () => removeEventListener("keydown", key, true);
  }, [sheet, open]);
  if (!open) return null;

  const list = (
    <>
      {groupByDay(sessions, now).map((g) => (
        <section key={g.label} className={s.group}>
          <h2 className={`${s.day} t-caption`}>{g.label}</h2>
          <ul className={s.items}>
            {g.sessions.map((p) => {
              const line = sessionLine(p);
              return (
                <li key={p.id}>
                  <a className={s.item} href={sessionUrl(p.id)} aria-current={p.id === current ? "page" : undefined}>
                    <span className={s.title}>{p.title}</span>
                    <span className={`${s.line} t-caption`}>
                      {line.live ? <span className={s.liveDot} data-run={p.run != null || undefined} aria-hidden="true" /> : p.verdict ? <VerdictMark verdict={p.verdict} /> : null}
                      <span className={`${s.lineText} num`}>{line.text}</span>
                    </span>
                  </a>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
      {more ? (
        <button type="button" className={`btn small ${s.more}`} onClick={onMore}>
          {t.more}
        </button>
      ) : null}
    </>
  );

  if (mode === "inline")
    return (
      <nav aria-label={t.label} className={s.inline}>
        {list}
      </nav>
    );

  const nav = (
    <nav aria-label={t.label} className={s.sidebar} data-mode={mode}>
      <div className={s.top}>
        <span className={s.site}>{copy.site.SITE}</span>
        <button type="button" className={`btn small quiet ${s.icon}`} aria-label={t.hide} title={t.hide} onClick={onClose}>
          {sheet ? <Close /> : <PanelClose className={s.mirror} />}
        </button>
      </div>
      <div className={s.new}>
        <a className={`btn primary ${s.newButton}`} href="/">
          <Plus />
          {t.newSession}
        </a>
      </div>
      <div className={s.list}>{list}</div>
      <div className={`${s.foot} t-caption`}>
        {ownKey ? <KeyFoot /> : null}
        <span>{copy.site.BUILT_ON}</span>
      </div>
    </nav>
  );
  if (!sheet) return nav;
  return (
    <>
      <div className={s.away} onClick={onClose} aria-hidden="true" />
      <div ref={focus} className={s.sheet} role="dialog" aria-modal="true" aria-label={t.label}>
        {nav}
      </div>
    </>
  );
}
