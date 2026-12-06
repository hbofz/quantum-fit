import { useEffect, useMemo, useReducer, useRef, useState, type CSSProperties } from "react";
import * as copy from "../copy";
import { connect, type StreamStatus } from "../state/stream";
import { addFiles, Composer } from "../ui/Composer";
import { Alert, Folder, Menu, Moon, Panel, PanelClose, Sun } from "../ui/glyphs";
import { Narration } from "../ui/Narration";
import { EndSession, useTheme } from "../ui/session";
import { sessionActions, type FilesListing, type SessionActions } from "./actions";
import { conversationNodes, Notice } from "./Conversation";
import { FilesPanel } from "./FilesPanel";
import s from "./Shell.module.css";
import { InputPane } from "./InputPane";
import { Inspector } from "./Inspector";
import { OutputPane } from "./OutputPane";
import { useSheetFocus } from "./focus";
import { OutputsStrip, useRose } from "./OutputsStrip";
import { QuantumTab } from "./QuantumTab";
import { Sidebar, useHistory, useSidebarDocked, withOwnRow, type History } from "./Sidebar";
import { initialSession, reduceSession } from "./reduce";
import { latestRecorded, opensWorkspace, QUANTUM_TAB, selectConversation, selectComposer, selectRuns, selectStatus, selectSteps, selectTabs } from "./select";
import type { SessionState, QuantumRecordData } from "./types";

const t = copy.site;

type Layout = "desk" | "phone";

const layoutNow = (): Layout => (matchMedia("(min-width: 900px)").matches ? "desk" : "phone");

/** The conversation with the workspace beside it from 900 px, one column with full-screen sheets on a phone. */
function useLayout() {
  const [layout, setLayout] = useState(layoutNow);
  useEffect(() => {
    const update = () => setLayout(layoutNow());
    addEventListener("resize", update);
    return () => removeEventListener("resize", update);
  }, []);
  return layout;
}

/** Seconds since the epoch, ticking each second while a quantum run is live or the agent works; a fixed time when given. */
function useNow(live: boolean, fixed?: number) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (fixed !== undefined || !live) return;
    setNow(Date.now() / 1000);
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [live, fixed]);
  return fixed ?? now;
}

const closedKey = (sessionId: string) => `workspace-closed:${sessionId}`;

/** Whether the person closed this session's workspace, as remembered in this tab; false where storage is off. */
export function closedRemembered(sessionId?: string): boolean {
  try {
    return !!sessionId && sessionStorage.getItem(closedKey(sessionId)) === "1";
  } catch {
    return false;
  }
}

/** Remembers in this tab whether the person closed the workspace, so a reload keeps it as they left it. */
export function rememberClosed(sessionId: string | undefined, closed: boolean) {
  if (!sessionId) return;
  try {
    if (closed) sessionStorage.setItem(closedKey(sessionId), "1");
    else sessionStorage.removeItem(closedKey(sessionId));
  } catch {
    // without storage the choice lasts until the page reloads
  }
}

const seenKey = (sessionId: string) => `workspace-seen:${sessionId}`;

/** What this tab has looked at in the session, and when it first opened it; nothing where storage is off. */
export function seenRemembered(sessionId?: string): { opened?: number; seen: Record<string, number> } {
  try {
    const v = sessionId ? JSON.parse(sessionStorage.getItem(seenKey(sessionId)) ?? "null") : null;
    if (typeof v?.opened === "number" && v.seen && typeof v.seen === "object") return v;
  } catch {
    // unreadable or unavailable storage remembers nothing
  }
  return { seen: {} };
}

/** Remembers in this tab what has been looked at, so a reload marks as new only what never was. */
export function rememberSeen(sessionId: string | undefined, opened: number, seen: Record<string, number>) {
  if (!sessionId) return;
  try {
    sessionStorage.setItem(seenKey(sessionId), JSON.stringify({ opened, seen }));
  } catch {
    // without storage what was seen lasts until the page reloads
  }
}

/** How long the event stream must be quiet before the page counts as caught up with the session's history. */
const CAUGHT_UP_MS = 1000;

/** A failed record request is tried once more after this long. */
export const RECORD_RETRY_MS = 2000;

/** Asks for a run's record, and once more after a pause when that fails or throws; `found` hears only of a record. */
export function loadRecord(record: SessionActions["record"], id: string, found: (r: QuantumRecordData) => void, again = true): Promise<void> {
  return record(id)
    .catch(() => undefined)
    .then((r) => {
      if (r) found(r);
      else if (again) setTimeout(() => void loadRecord(record, id, found, false), RECORD_RETRY_MS);
    });
}

/** How a test opens the shell: the inspector on a step, the sheet of an output or the Quantum tab, the workspace closed, the sessions sheet open, at a fixed time. */
export type Initial = { inspector?: number; sheet?: string; now?: number; opened?: number; workspace?: "closed"; expanded?: boolean; sidebar?: "open"; file?: string };

type Props = {
  state: SessionState;
  connection: StreamStatus;
  actions: SessionActions;
  sidebar: History & { current?: string };
  initial?: Initial;
  sessionId?: string;
};

/** A session: the conversation, and the workspace that slides open beside it with what the agent made. */
export function SessionShell({ state, connection, actions, sidebar, initial = {}, sessionId }: Props) {
  const layout = useLayout();
  const desk = layout === "desk";
  const [theme, toggleTheme] = useTheme();
  const [docked, toggleSidebar, wide] = useSidebarDocked();
  const [sessionsOpen, setSessionsOpen] = useState(initial.sidebar === "open");
  useEffect(() => {
    if (docked) setSessionsOpen(false);
  }, [docked]);
  const live = Object.values(state.jobs).some((j) => j.state === "queued" || j.state === "running");
  const now = useNow(live || state.status === "working", initial.now);
  const status = selectStatus(state, connection, now);
  const steps = useMemo(() => selectSteps(state), [state.steps, state.jobs]);
  const composer = selectComposer(state);

  // each finished run's record is asked for, and asked once more if that fails; the Quantum tab shows the ones the server has
  const [records, setRecords] = useState<Record<string, QuantumRecordData>>({});
  const tried = useRef(new Set<string>());
  useEffect(() => {
    for (const j of Object.values(state.jobs)) {
      if (j.state !== "done" || tried.current.has(j.id)) continue;
      tried.current.add(j.id);
      void loadRecord(actions.record, j.id, (r) => setRecords((had) => ({ ...had, [j.id]: r })));
    }
  }, [state.jobs]);

  const [remembered] = useState(() => seenRemembered(sessionId));
  const [seen, setSeen] = useState(remembered.seen);
  // what was published before this tab first opened the session counts as seen, so a session opened again is not all
  // dots, and a reload keeps both that time and what was looked at since
  const [opened] = useState(() => initial.opened ?? initial.now ?? remembered.opened ?? Date.now() / 1000);
  useEffect(() => rememberSeen(sessionId, opened, seen), [seen]);
  const before = (title: string) => state.outputs[title].versions.findLast((v) => v.at <= opened)?.version ?? 0;
  const seenAll = { ...seen, ...Object.fromEntries(state.order.map((title) => [title, Math.max(seen[title] ?? 0, before(title))])) };
  const newest = (tabs: { at: number }[]) => Math.max(0, ...tabs.map((tab) => tab.at));
  const [picked, setPicked] = useState(() => (initial.sheet ? { id: initial.sheet, at: newest(selectTabs(state, {}, {}, opened).tabs) } : undefined));
  const { tabs, selected } = selectTabs(state, records, seenAll, opened, picked);
  const tab = tabs.find((x) => x.id === selected);
  const output = tab?.kind === "output" ? state.outputs[tab.id] : undefined;
  const quantum = tab?.kind === "quantum";
  const runs = selectRuns(state, records, now);
  // the run the Quantum tab shows: the one last opened, else the newest
  const [run, setRun] = useState<string>();
  const shownRun = runs.find((r) => r.id === run)?.id ?? runs[0]?.id;
  const [versions, setVersions] = useState<Record<string, number>>({});
  const version = output && (output.versions.find((v) => v.version === versions[output.title]) ?? output.versions.at(-1)!);

  const [inspecting, setInspecting] = useState(initial.inspector);
  const [closedByUser, setClosed] = useState(() => initial.workspace === "closed" || closedRemembered(sessionId));
  const setClosedByUser = (closed: boolean) => {
    setClosed(closed);
    rememberClosed(sessionId, closed);
  };
  const [open, setOpen] = useState(() => opensWorkspace([], tabs, closedByUser) || initial.inspector !== undefined || !!initial.file);
  const [view, setView] = useState<"tab" | "files">("tab");
  // a file the person attached, open over the tab or the files panel it was opened from
  const [file, setFile] = useState<{ name: string; from: "tab" | "files" } | undefined>(() => (initial.file ? { name: initial.file, from: "tab" } : undefined));
  const [sheet, setSheet] = useState(!!initial.sheet || initial.inspector !== undefined || !!initial.file);
  const [files, setFiles] = useState<FilesListing>();
  const [draft, setDraft] = useState<File[]>([]);
  const [refusal, setRefusal] = useState<string>();
  const [continuing, setContinuing] = useState(false);

  // a run's record that moves the selection to the Quantum tab shows that run, whatever was picked or started since
  const quantumAt = tabs.find((x) => x.kind === "quantum")?.at ?? 0;
  const quantumBefore = useRef(quantumAt);
  useEffect(() => {
    if (quantumAt > quantumBefore.current && selected === QUANTUM_TAB) setRun(latestRecorded(state, records)?.id);
    quantumBefore.current = quantumAt;
  }, [quantumAt]);

  // the history a page replays as it opens raises no count; only a rise after it has caught up does
  const [caughtUp, setCaughtUp] = useState(initial.now !== undefined);
  useEffect(() => {
    if (caughtUp || state.lastSeq < 0) return;
    // A quiet second stands for the end of the replay; a marker from the server would be exact
    const timer = setTimeout(() => setCaughtUp(true), CAUGHT_UP_MS);
    return () => clearTimeout(timer);
  }, [state.lastSeq, caughtUp]);

  // the first output, or the first run's record, opens the workspace unless the person closed it
  const tabsBefore = useRef(tabs);
  const tabKey = tabs.map((x) => (x.hasRecord ? `${x.id} recorded` : x.id)).join("\n");
  useEffect(() => {
    if (opensWorkspace(tabsBefore.current, tabs, closedByUser)) setOpen(true);
    tabsBefore.current = tabs;
  }, [tabKey]);

  // with nothing to show the workspace shuts, so it is never an empty pane, and it opens again only as the first tab
  // would open it
  const showable = tabs.length > 0 || inspecting !== undefined || view === "files" || file !== undefined;
  const shown = desk && open && showable;
  useEffect(() => {
    if (open && !showable) setOpen(false);
  }, [open, showable]);
  const filesShown = shown && view === "files" && inspecting === undefined && !file;
  // the attached file on screen, which reads Showing under its message
  const fileShown = file && inspecting === undefined && (desk ? shown : sheet) ? file.name : undefined;

  // what the viewer is looking at counts as seen
  const looking = !file && (desk ? shown && view === "tab" && inspecting === undefined : sheet && inspecting === undefined);
  const at = tab?.kind === "quantum" ? tab.at : (version?.version ?? 0);
  useEffect(() => {
    if (selected && looking) setSeen((had) => (had[selected] >= at ? had : { ...had, [selected]: at }));
  }, [selected, at, looking]);

  // the file list follows the work: a finished step or a new output may have changed it
  const finished = state.steps.filter((st) => st.finishedAt !== undefined).length;
  useEffect(() => {
    let gone = false;
    actions.files().then((f) => gone || (f && setFiles(f)));
    return () => void (gone = true);
  }, [finished, state.order.length, state.turns.length, state.status]);

  const closeInspector = () => {
    setInspecting(undefined);
    if (!desk) setSheet(false);
  };

  // Escape closes the inspector, then an attached file, then the files, then a phone's sheet; never a workspace with tabs in it
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.fullscreenElement) return;
      if (inspecting !== undefined) closeInspector();
      else if (file) leaveFile();
      else if (desk && view === "files") setView("tab");
      else if (!desk && sheet) setSheet(false);
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [inspecting, view, sheet, desk, file]);

  const reveal = () => (desk ? setOpen(true) : setSheet(true));
  const inspect = (id: number | undefined) => {
    if (id === undefined) return;
    setInspecting(id);
    reveal();
  };
  const back = () => {
    closeInspector();
    setView("tab");
  };
  const openTab = (id: string) => {
    setPicked({ id, at: newest(tabs) });
    setInspecting(undefined);
    setFile(undefined);
    setView("tab");
    reveal();
  };
  const openOutput = (title: string) => state.outputs[title] && openTab(title);
  const openRun = (jobId: string) => {
    setRun(jobId);
    openTab(QUANTUM_TAB);
  };
  const openInput = (name: string) => {
    setInspecting(undefined);
    setFile({ name, from: filesShown ? "files" : "tab" });
    reveal();
  };
  /** Back from an attached file: to the files panel or tab it was opened over; on a phone, out of the sheet. */
  const leaveFile = () => {
    setView(file?.from ?? "tab");
    setFile(undefined);
    if (!desk) setSheet(false);
  };
  const fileBack = file?.from === "files" ? t.inputFile.backToFiles : tab ? t.inspector.back(tab.title) : t.inputFile.close;
  /** The last step that read or wrote the file, else the first step. */
  const openFile = (path: string) => inspect((steps.findLast((st) => st.read.includes(path) || st.wrote.includes(path)) ?? steps[0])?.id);
  const continueSession = async () => {
    setContinuing(true);
    const r = await actions.continueSession();
    setContinuing(false);
    setRefusal(r);
  };

  const title = state.turns[0]?.text.split("\n")[0].trim();
  // the tab the workspace is showing, whose card in the conversation reads Showing
  const showingTab = shown && view === "tab" && inspecting === undefined && !file ? selected : undefined;
  const chip = (
    <span className={s.status} data-dot={status.dot} title={status.word}>
      {status.dot === "error" ? <Alert width={14} height={14} /> : <span className={`${s.statusDot} ${status.dot === "quantum" || status.dot === "working" ? "live-dot" : ""}`} aria-hidden="true" />}
      <span className={s.statusWord}>{status.word}</span>
    </span>
  );
  // once the session has ended, Continue in a new session under the conversation is the one way on
  const retryButton = status.retry && state.status !== "ended" ? (
    <button type="button" className="btn small quiet" onClick={() => (status.word === t.status.lost ? location.reload() : continueSession())}>
      {t.RETRY}
    </button>
  ) : null;
  const unseen = tabs.some((x) => x.unseen);
  const rose = useRose(tabs.length, caughtUp);
  const inspectorSheet = useSheetFocus<HTMLDivElement>(!desk && sheet && inspecting !== undefined);

  const inspector =
    inspecting !== undefined ? (
      <Inspector steps={steps} selected={inspecting} onSelect={setInspecting} onBack={back} jobs={state.jobs} now={now} backTo={desk ? tab?.title : undefined} />
    ) : null;
  const quantumTab = (onBack?: () => void) => <QuantumTab runs={runs} selected={shownRun ?? ""} onSelect={setRun} records={records} onBack={onBack} />;

  const phoneSheet = desk || !sheet ? null : inspector ? (
    <div ref={inspectorSheet} className={s.sheet} role="dialog" aria-modal="true" aria-label={t.inspector.title}>
      {inspector}
    </div>
  ) : file ? (
    <InputPane key={file.name} name={file.name} preview={actions.preview} back={copy.site.workspace.back} onBack={leaveFile} phone />
  ) : output && version ? (
    <OutputPane output={output} version={version} onVersion={(v) => setVersions({ ...versions, [output.title]: v })} onBack={() => setSheet(false)} />
  ) : quantum ? (
    quantumTab(() => setSheet(false))
  ) : null;

  const workspace = desk ? (
    <section className={s.work} aria-label={t.workspace.label} inert={!shown} aria-hidden={!shown || undefined}>
      {showable ? (
        <div className={s.workInner}>
          <div className={s.workHead}>
            <OutputsStrip tabs={tabs} selected={selected} showing={inspecting === undefined && view === "tab" && !file} onSelect={openTab} counting={caughtUp} />
            <button
              type="button"
              className={`btn small quiet ${s.icon}`}
              aria-label={t.workspace.files}
              title={t.workspace.files}
              aria-pressed={filesShown}
              onClick={() => {
                setInspecting(undefined);
                setFile(undefined);
                setView(filesShown ? "tab" : "files");
              }}
            >
              <Folder />
            </button>
            <button
              type="button"
              className={`btn small quiet ${s.icon}`}
              aria-label={t.workspace.close}
              title={t.workspace.close}
              onClick={() => {
                setOpen(false);
                setClosedByUser(true);
              }}
            >
              <PanelClose />
            </button>
          </div>
          <div className={s.workBody} data-flush={inspector || file ? "" : undefined}>
            {inspector ??
              (file ? (
                <InputPane key={file.name} name={file.name} preview={actions.preview} back={fileBack} onBack={leaveFile} />
              ) : view === "files" ? (
                <FilesPanel files={files} onFile={openFile} onInput={openInput} />
              ) : output && version ? (
                <OutputPane output={output} version={version} onVersion={(v) => setVersions({ ...versions, [output.title]: v })} />
              ) : quantum ? (
                quantumTab()
              ) : null)}
          </div>
        </div>
      ) : null}
    </section>
  ) : null;

  return (
    <div className={s.shell} style={{ "--sidebar-w": docked ? "256px" : "0px" } as CSSProperties}>
      <Sidebar
        {...sidebar}
        sessions={withOwnRow(sidebar.sessions, sidebar.current ?? sessionId, state)}
        current={sidebar.current ?? sessionId}
        now={now}
        mode={docked ? "dock" : "sheet"}
        open={docked || sessionsOpen}
        onClose={docked ? toggleSidebar : () => setSessionsOpen(false)}
        ownKey={state.ownKey}
      />
      <div className={s.main}>
        <header className={s.header}>
          {docked ? null : wide ? (
            <button type="button" className={`btn small quiet ${s.icon} ${s.lead}`} aria-label={t.sidebar.show} title={t.sidebar.show} onClick={toggleSidebar}>
              <Panel className={s.mirror} />
            </button>
          ) : (
            <button type="button" className={`btn small quiet ${s.icon} ${s.lead}`} aria-label={t.sidebar.label} title={t.sidebar.label} onClick={() => setSessionsOpen(true)}>
              <Menu />
            </button>
          )}
          {docked ? null : (
            <a className={s.site} href="/">
              {t.SITE}
            </a>
          )}
          {title ? (
            <>
              {docked ? null : <span className={s.sep} aria-hidden="true" />}
              <span className={s.title}>{title}</span>
            </>
          ) : null}
          <div className={s.right}>
            {desk && tabs.length && !shown ? (
              <button
                type="button"
                className={`btn small quiet ${s.reopen}`}
                aria-label={t.workspace.reopen(tabs.length, unseen)}
                onClick={() => {
                  setOpen(true);
                  setClosedByUser(false);
                }}
              >
                <Panel />
                {t.workspace.button}
                <span className={`num ${s.count}`} data-rose={rose || undefined}>
                  {tabs.length}
                </span>
                {unseen ? <span className={s.dot} aria-hidden="true" /> : null}
              </button>
            ) : null}
            {desk ? (
              <>
                {chip}
                {retryButton}
              </>
            ) : null}
            {state.status !== "ended" && connection !== "closed" ? <EndSession onEnd={actions.end} /> : null}
            <button type="button" className={`btn small quiet ${s.icon}`} aria-label={copy.themeSwitch(theme)} title={copy.themeSwitch(theme)} onClick={toggleTheme}>
              {theme === "dark" ? <Sun /> : <Moon />}
            </button>
            {docked ? null : <span className={s.built}>{copy.site.BUILT_ON}</span>}
          </div>
        </header>

        {desk ? null : (
          <div className={s.statusLine}>
            {chip}
            {retryButton}
          </div>
        )}

        <div className={s.body} data-layout={layout} data-open={shown || undefined}>
          <div className={s.conversation}>
            <Narration
              entries={conversationNodes({
                items: selectConversation(state, now, records),
                now,
                instant: initial.now !== undefined,
                onStep: inspect,
                onOpenOutput: openOutput,
                onOpenRun: openRun,
                current: showingTab,
                currentRun: showingTab === QUANTUM_TAB ? shownRun : undefined,
                onOpenFile: openInput,
                currentFile: fileShown,
                expanded: initial.expanded,
              })}
              empty={t.HOME_STATEMENT}
              onDropFiles={composer.disabled ? undefined : (dropped) => setDraft((have) => addFiles(have, dropped))}
            >
              {state.status === "ended" ? (
                <div className={s.ended}>
                  <p className="t-body">{t.ENDED_NOTE}</p>
                  <button type="button" className="btn primary" disabled={continuing} onClick={continueSession}>
                    {t.CONTINUE_IN_NEW}
                  </button>
                  {refusal ? (
                    <div role="alert">
                      <Notice lead={t.notice.notContinued} rest={refusal} tone="ink" />
                    </div>
                  ) : null}
                </div>
              ) : (
                <Composer
                  files={draft}
                  setFiles={setDraft}
                  onSend={actions.send}
                  disabled={composer.disabled}
                  placeholder={t.REPLY}
                  onStop={state.status === "working" ? actions.stop : undefined}
                />
              )}
            </Narration>
          </div>
          {workspace}
        </div>
        {phoneSheet}
      </div>
    </div>
  );
}

/** A session followed over its event stream. */
export function SessionPage({ id, ownKey }: { id: string; ownKey: boolean }) {
  const [state, dispatch] = useReducer(reduceSession, { ...initialSession, ownKey });
  const [connection, setConnection] = useState<StreamStatus>("open");
  const actions = useMemo(() => sessionActions(id, ownKey), [id, ownKey]);
  // the session's own row follows its status and its quantum runs starting and ending
  const runs = Object.values(state.jobs).filter((j) => j.state === "queued" || j.state === "running").map((j) => j.id);
  const sidebar = useHistory(`${state.status} ${runs.join(" ")}`);
  useEffect(() => connect(id, dispatch, setConnection), [id]);
  // a stream refused before any event: no such session, or not signed in; the home page sorts out which
  useEffect(() => {
    if (connection === "closed" && state.lastSeq < 0) location.assign("/");
  }, [connection, state.lastSeq]);
  return <SessionShell state={state} connection={connection} actions={actions} sidebar={sidebar} sessionId={id} />;
}
