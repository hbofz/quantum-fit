import { useEffect, useRef, useState } from "react";
import * as copy from "../copy";
import { AlertHollow, Chevron } from "../ui/glyphs";
import s from "./Inspector.module.css";
import { JobCard } from "./JobCard";
import type { selectSteps } from "./select";
import type { QJob } from "./types";

const t = copy.site.inspector;
const SHOWN_LINES = 40;

type Step = ReturnType<typeof selectSteps>[number];

type Props = {
  steps: Step[];
  selected?: number;
  onSelect: (id: number) => void;
  onBack: () => void;
  /** Every quantum run by id; a quantum step shows its own in full. */
  jobs: Record<string, QJob>;
  now: number;
  /** The title of the tab Back returns to; without one Back says only Back. */
  backTo?: string;
};

/** What a step ran: a command, a script, or else its input as it came. */
function ran(st: Step): { caption: string; text: string } | undefined {
  const input = st.input ?? {};
  if (st.name === "bash" && typeof input.command === "string") return { caption: t.command, text: input.command };
  if (st.name === "write" && typeof input.content === "string") return { caption: t.script, text: input.content };
  if (st.name === "edit" && typeof input.new_string === "string") return { caption: t.script, text: input.new_string };
  if (st.name === "read" || st.name === "todo_write") return undefined; // the file it read is listed below
  const keys = Object.keys(input);
  return keys.length ? { caption: t.input, text: JSON.stringify(input, null, 2) } : undefined;
}

/** JSON set out on lines, so a tool's result reads as a record; any other text as it came. */
function readable(text: string) {
  if (!/^\s*[{[]/.test(text)) return text;
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function Output({ text: raw }: { text: string }) {
  const [all, setAll] = useState(false);
  const text = readable(raw);
  const lines = text.replace(/\n$/, "").split("\n");
  const long = lines.length > SHOWN_LINES;
  return (
    <>
      <pre className={s.pre}>{all || !long ? text : lines.slice(0, SHOWN_LINES).join("\n")}</pre>
      {long && !all ? (
        <button type="button" className="btn small quiet" onClick={() => setAll(true)}>
          {t.showAll(lines.length)}
        </button>
      ) : null}
    </>
  );
}

function Detail({ step: st, jobs, now }: { step: Step; jobs: Record<string, QJob>; now: number }) {
  const code = ran(st);
  const job = st.jobId ? jobs[st.jobId] : undefined;
  return (
    <div className={s.detail}>
      <div className={s.detailHead}>
        <h3 className="t-title">{st.label}</h3>
        <span className={`${s.time} t-small num`}>{st.status === "running" ? copy.RUNNING : st.status === "stopped" ? copy.STOPPED : st.duration}</span>
      </div>
      {st.status === "failed" ? (
        <p className={`${s.failed} t-small`}>
          <AlertHollow width={14} height={14} />
          {t.stoppedWithError}
        </p>
      ) : null}
      {job ? <JobCard job={job} now={now} /> : null}
      {code ? (
        <section className={s.block}>
          <h4 className={`${s.caption} t-caption`}>{code.caption}</h4>
          <pre className={s.pre}>{code.text}</pre>
        </section>
      ) : null}
      <section className={s.block}>
        <h4 className={`${s.caption} t-caption`}>{t.output}</h4>
        {st.output ? (
          <Output key={st.id} text={st.output} />
        ) : (
          <p className={`${s.quiet} t-small`}>{st.status === "running" ? t.waiting : t.noOutput}</p>
        )}
      </section>
      {[
        [t.read, st.read],
        [t.wrote, st.wrote],
      ].map(([caption, paths]) =>
        paths.length ? (
          <section key={caption as string} className={s.block}>
            <h4 className={`${s.caption} t-caption`}>{caption}</h4>
            <ul className={`${s.paths} t-small`}>
              {(paths as string[]).map((p) => (
                <li key={p}>
                  <code>{p}</code>
                </li>
              ))}
            </ul>
          </section>
        ) : null,
      )}
    </div>
  );
}

/** Every step the agent took on the left; on the right what the chosen one ran, what came back and the files it used. */
export function Inspector({ steps, selected, onSelect, onBack, jobs, now, backTo }: Props) {
  const step = steps.find((st) => st.id === selected);
  const list = useRef<HTMLOListElement>(null);
  // the chosen step is brought into view when the inspector opens on it
  useEffect(() => {
    list.current?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" }); // it returns a promise in newer browsers
  }, []);
  return (
    <section className={s.inspector} aria-label={t.title}>
      <div className={s.head}>
        <button type="button" className={`btn small quiet ${s.back}`} onClick={onBack}>
          <Chevron />
          {t.back(backTo)}
        </button>
        <span className={`${s.count} t-small`}>{t.steps(steps.length)}</span>
      </div>
      <div className={s.body}>
        <ol ref={list} className={s.steps}>
          {steps.map((st, i) => (
            <li key={st.id}>
              <button
                type="button"
                className={`${s.step} t-small`}
                aria-current={st.id === selected || undefined}
                data-status={st.status}
                onClick={() => onSelect(st.id)}
              >
                <span className={`${s.n} num`}>{i + 1}</span>
                <span className={s.label}>{st.label}</span>
                <span className={`${s.time} num`}>{st.status === "running" ? copy.RUNNING : st.status === "failed" ? copy.FAILED : st.status === "stopped" ? copy.STOPPED : st.duration}</span>
              </button>
            </li>
          ))}
        </ol>
        {step ? <Detail step={step} jobs={jobs} now={now} /> : <p className={`${s.none} t-small`}>{t.none}</p>}
      </div>
    </section>
  );
}
