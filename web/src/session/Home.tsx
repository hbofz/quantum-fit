import { useEffect, useRef, useState } from "react";
import { getJson, type Refusal } from "../api";
import * as copy from "../copy";
import { Composer } from "../ui/Composer";
import { AlertHollow, Moon, Panel, Paperclip, Sun } from "../ui/glyphs";
import { useTheme } from "../ui/session";
import { sendFirst, sessionUrl, startSession, uploadRefusal } from "./actions";
import s from "./Home.module.css";
import { KeyFoot, Sidebar, useHistory, useSidebarDocked, type History } from "./Sidebar";

export type Sample = { id: string; title: string; prompt: string; files: string[] };

const t = copy.site;
const SUMMARY = 160;

/**
 * A sample's request shortened to whole sentences, so the two lines its card shows end on a sentence of its own rather
 * than on an ellipsis after a full stop; the whole request fills the composer when the card is chosen.
 */
export function sampleSummary(prompt: string): string {
  const sentences = prompt.trim().split(/(?<=[.?!])\s+/);
  let out = sentences[0];
  for (const next of sentences.slice(1)) {
    if (out.length + 1 + next.length > SUMMARY) break;
    out += ` ${next}`;
  }
  return out;
}

type Props = {
  samples: Sample[];
  sidebar: History;
  /** The time the sessions are grouped by day against; now unless given. */
  now?: number;
  liveEnabled: boolean;
  ownKey?: boolean;
  onStart: (text: string, files: File[]) => Promise<Refusal>;
};

async function sampleFiles(sample: Sample): Promise<File[]> {
  return Promise.all(
    sample.files.map(async (name) => {
      const r = await fetch(`/api/samples/${encodeURIComponent(sample.id)}/${encodeURIComponent(name)}`);
      if (!r.ok) throw new Error(r.statusText);
      return new File([await r.blob()], name);
    }),
  );
}

/**
 * The quiet first screen: what the site does, the composer and the four sample problems, with the sessions docked on
 * the left of a wide page, or listed under the samples on a narrower one.
 */
export function Home({ samples, sidebar, now = Date.now() / 1000, liveEnabled, ownKey, onStart }: Props) {
  const [theme, toggleTheme] = useTheme();
  const [docked, toggleSidebar, wide] = useSidebarDocked();
  const [files, setFiles] = useState<File[]>([]);
  const [draft, setDraft] = useState({ key: 0, text: "" });
  const [loading, setLoading] = useState<string>();
  const [failed, setFailed] = useState(false);
  const off = liveEnabled ? undefined : t.home.liveOff;

  const fill = async (sample: Sample) => {
    setLoading(sample.id);
    setFailed(false);
    try {
      setFiles(await sampleFiles(sample));
      setDraft((d) => ({ key: d.key + 1, text: sample.prompt }));
    } catch {
      setFailed(true);
    }
    setLoading(undefined);
  };

  return (
    <div className={s.page}>
      <Sidebar {...sidebar} now={now} mode="dock" open={docked} onClose={toggleSidebar} ownKey={ownKey} />
      <div className={s.column}>
        <header className={s.header}>
          {wide && !docked ? (
            <button type="button" className={`btn small quiet ${s.icon} ${s.lead}`} aria-label={t.sidebar.show} title={t.sidebar.show} onClick={toggleSidebar}>
              <Panel className={s.mirror} />
            </button>
          ) : null}
          {docked ? null : <span className={s.site}>{t.SITE}</span>}
          <div className={s.right}>
            <button type="button" className={`btn small quiet ${s.icon}`} aria-label={copy.themeSwitch(theme)} title={copy.themeSwitch(theme)} onClick={toggleTheme}>
              {theme === "dark" ? <Sun /> : <Moon />}
            </button>
            {docked ? null : <span className={s.built}>{copy.site.BUILT_ON}</span>}
          </div>
        </header>
        <main className={s.main}>
          <h1 className={`${s.statement} t-heading`}>{t.HOME_STATEMENT}</h1>
          <p className={`${s.homeLede} t-body`}>{t.HOME_LEDE}</p>
          <div className={s.composer}>
            <Composer
              key={draft.key}
              initialText={draft.text}
              files={files}
              setFiles={setFiles}
              onSend={onStart}
              disabled={off}
              placeholder={t.home.placeholder}
            />
          </div>

          {samples.length ? (
            <section className={s.section} aria-labelledby="samples-title">
              <h2 id="samples-title" className={`${s.label} t-caption`}>
                {t.home.samples}
              </h2>
              {failed ? (
                <p className="error t-small" role="alert">
                  <AlertHollow />
                  <strong>{t.home.notAttached}</strong>
                  <span>{t.home.filesFailed}</span>
                </p>
              ) : null}
              <ul className={s.samples}>
                {samples.map((x) => (
                  <li key={x.id}>
                    <button type="button" className={s.sample} disabled={!!off || loading !== undefined} onClick={() => fill(x)}>
                      <span className={`${s.sampleTitle} t-body`}>{x.title}</span>
                      <span className={`${s.prompt} t-small`}>{sampleSummary(x.prompt)}</span>
                      <span className={`${s.sampleFiles} t-caption`}>
                        {x.files.map((f) => (
                          <span key={f}>
                            <Paperclip width={12} height={12} />
                            {f}
                          </span>
                        ))}
                      </span>
                      <span className={`${s.use} t-small`} aria-hidden="true">
                        {t.home.use}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {!wide && sidebar.sessions.length ? (
            <section className={s.section} aria-labelledby="sessions-title">
              <h2 id="sessions-title" className="t-title">
                {t.sidebar.label}
              </h2>
              <Sidebar {...sidebar} now={now} mode="inline" open onClose={() => undefined} />
            </section>
          ) : null}
          {/* without the docked sidebar, its key and Sign out still have a place on the home page */}
          {!wide && ownKey ? (
            <div className={s.section}>
              <KeyFoot />
            </div>
          ) : null}
        </main>
      </div>
    </div>
  );
}

/** The home screen with its data, starting a session with the first message and moving to it. */
export function HomePage({ liveEnabled, ownKey }: { liveEnabled: boolean; ownKey: boolean }) {
  const [samples, setSamples] = useState<Sample[]>();
  const sidebar = useHistory();
  // a session the server kept after refusing its first message is used for the next try, not left empty
  const made = useRef<string | undefined>(undefined);
  useEffect(() => {
    getJson<Sample[]>("/api/samples").then((x) => setSamples(x ?? []));
  }, []);
  if (!samples) return null;
  return (
    <Home
      samples={samples}
      sidebar={sidebar}
      liveEnabled={liveEnabled}
      ownKey={ownKey}
      onStart={async (text, files) => {
        const tooLarge = uploadRefusal(files);
        if (tooLarge) return tooLarge;
        let id = made.current;
        if (!id) {
          const r = await startSession(undefined, files, ownKey);
          if ("refusal" in r) return r.refusal;
          id = made.current = r.id;
        }
        const { refusal, discarded } = await sendFirst(id, text, files);
        if (discarded) made.current = undefined;
        if (refusal) return refusal;
        location.assign(sessionUrl(id));
      }}
    />
  );
}
