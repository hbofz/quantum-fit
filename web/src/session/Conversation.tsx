import { useEffect, useState, type ReactNode } from "react";
import * as copy from "../copy";
import { Alert, AlertHollow, Caret, Check, Loop, Ring } from "../ui/glyphs";
import { Ask } from "../ui/Narration";
import { AgentText, plain } from "../ui/text";
import s from "./Conversation.module.css";
import { JobCard } from "./JobCard";
import { OutputCard } from "./OutputCard";
import type { ConversationItem, StepRow } from "./select";

const t = copy.site;

/**
 * A line that is happening now: read once as it is, and shown as one span per letter whose opacity dips in turn, so
 * a wave runs along it. Under reduced motion it is plain text.
 */
export function Shimmer({ text }: { text: string }) {
  return (
    <>
      <span className={s.hidden}>{text}</span>
      <span className={s.shimmer} aria-hidden="true">
        {[...text].map((ch, i) => (
          <span key={i} style={{ animationDelay: `${i * 45}ms` }}>
            {ch}
          </span>
        ))}
      </span>
    </>
  );
}

/** A dot for what is under way but not the live line. Nothing holds it once a stop or the session's end has come. */
const Still = ({ quantum }: { quantum?: boolean }) => <span className={s.still} data-still data-quantum={quantum || undefined} />;

/** The marks shared by a step and its group's line: done, retried and worked, stopped with an error, cut off by a stop. */
function Settled({ mark }: { mark: "done" | "retried" | "problem" | "stopped" }) {
  if (mark === "done") return <Check width={14} height={14} className={s.ok} />;
  if (mark === "retried") return <Loop width={14} height={14} className={s.retried} />;
  if (mark === "problem") return <AlertHollow width={14} height={14} className={s.problem} />;
  return <Ring width={14} height={14} />;
}

const SETTLED = { done: "done", recovered: "retried", failed: "problem", stopped: "stopped" } as const;

/** A step's mark: settled once it ends, else the live dot on the live line or a still dot, in cobalt while a quantum run is under way. */
function Mark({ row }: { row: StepRow }) {
  if (row.status !== "running") return <Settled mark={SETTLED[row.status]} />;
  const quantum = row.tone === "quantum";
  return row.live ? <span className="live-dot" data-quantum={quantum || undefined} /> : <Still quantum={quantum} />;
}

/**
 * A problem the person must act on, as one sentence and what to do next, with no box: a filled circle holding an
 * exclamation mark, the sentence in weight 600, then the rest. Crimson only when the session itself failed.
 */
export function Notice({ lead, rest, tone }: { lead: string; rest?: string; tone: "ink" | "err" }) {
  return (
    <div className={s.notice} data-tone={tone}>
      <Alert width={20} height={20} />
      <p>
        <span className={s.hidden}>{t.notice.label}</span>
        <strong>{lead}</strong>
        {rest ? ` ${rest}` : null}
      </p>
    </div>
  );
}

function Row({ row, onStep }: { row: StepRow; onStep: (id: number) => void }) {
  return (
    <li>
      <button type="button" className={s.row} title={t.OPEN_STEP} data-live={row.live || undefined} onClick={() => onStep(row.id)}>
        <span className={s.mark}>
          <Mark row={row} />
        </span>
        <span className={s.label}>
          {row.live ? <Shimmer text={plain(row.label)} /> : plain(row.label)}
          {row.note ? <span className={s.note}>, {row.note}</span> : null}
          {row.verifier ? <span className={`${s.tag} t-caption`}>{t.VERIFIER_TAG}</span> : null}
        </span>
        {row.duration ? <span className={`${s.time} id num`}>{row.duration}</span> : null}
      </button>
    </li>
  );
}

type Steps = Extract<ConversationItem, { kind: "steps" }>;

/**
 * A group of steps. While it is being added to, every row shows; once finished it is one summary line, a button that
 * opens the rows under it and closes them again.
 */
function StepsGroup({ item, onStep, expanded: start = false }: { item: Steps; onStep: (id: number) => void; expanded?: boolean }) {
  const [open, setOpen] = useState(start);
  const { verifier, summary } = item;
  const expanded = !item.finished || open;
  return (
    <div className={s.group}>
      {item.finished ? (
        <button type="button" className={s.summary} aria-expanded={open} onClick={() => setOpen(!open)}>
          <Caret className={s.disclosure} />
          <span className={s.mark}>
            <Settled mark={summary.mark} />
          </span>
          {summary.count ? <span className={s.count}>{summary.count}</span> : null}
          <span className={s.sentence}>{plain(summary.text)}{summary.retried ? "," : ""}</span>
          {summary.retried ? <span className={s.retriedWords}>{summary.retried}</span> : null}
          {summary.duration ? <span className={`${s.time} id num`}>{summary.duration}</span> : null}
        </button>
      ) : null}
      {expanded ? (
        <div className={item.finished ? s.opened : undefined}>
          {verifier ? <p className={`${s.title} t-small`}>{plain(verifier.title)}</p> : null}
          {item.rows.length ? (
            <ol className={s.rows}>
              {item.rows.map((row) => (
                <Row key={row.id} row={row} onStep={onStep} />
              ))}
            </ol>
          ) : null}
          {verifier?.texts.map((text, i) => <AgentText key={i} text={text} className={`${s.said} t-small`} />)}
          {verifier?.error ? (
            <p className={`${s.said} ${s.verifierError} t-small`}>
              <AlertHollow width={14} height={14} />
              <span>{verifier.error}</span>
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function Plan({ rows }: { rows: Extract<ConversationItem, { kind: "plan" }>["rows"] }) {
  return (
    <div className={s.plan} data-plan>
      <p className={`${s.planTitle} t-caption`}>{t.PLAN}</p>
      <ol className={s.rows}>
        {rows.map((r, i) => (
          <li key={i} className={s.planRow} data-status={r.status}>
            <span className={s.mark}>{r.status === "done" ? <Check width={14} height={14} className={s.ok} /> : r.status === "current" ? <Still /> : <Ring width={14} height={14} />}</span>
            <span className={s.label}>{plain(r.label)}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The length shown in the next frame of a reveal catching up: a fifteenth of what is left, at least three characters. */
export const revealNext = (shown: number, target: number) => Math.min(target, shown + Math.max(3, Math.ceil((target - shown) / 15)));

const reducedMotion = () => typeof matchMedia === "undefined" || matchMedia("(prefers-reduced-motion: reduce)").matches;

/**
 * Streamed text as the reader sees it. The reply often arrives in bursts, the first of them up to a couple of thousand
 * characters at once, so what is shown catches up over about a second and then keeps pace. Shown at once under reduced
 * motion or when `instant`.
 */
function StreamingText({ text, instant }: { text: string; instant: boolean }) {
  const [still] = useState(() => instant || reducedMotion());
  const [shown, setShown] = useState(still ? text.length : 0);
  const target = text.length;
  useEffect(() => {
    if (still || shown >= target) return;
    const frame = requestAnimationFrame(() => setShown((n) => revealNext(n, target)));
    return () => cancelAnimationFrame(frame);
  }, [still, shown, target]);
  return <AgentText text={still ? text : text.slice(0, shown)} className="t-narration" tail={<span className={s.caret} data-caret aria-hidden="true" />} />;
}

type Props = {
  items: ConversationItem[];
  now: number;
  /** Streamed text shows whole at once, as on a screen held at a fixed time. */
  instant?: boolean;
  onStep: (id: number) => void;
  onOpenOutput: (title: string) => void;
  onOpenRun: (jobId: string) => void;
  /** The title of the output open in the workspace, whose card is marked. */
  current?: string;
  /** The run the Quantum tab is showing in the workspace, whose card is marked. */
  currentRun?: string;
  /** Finished groups start open, as on a screen showing every step. */
  expanded?: boolean;
  /** Opens a file the person attached. */
  onOpenFile?: (name: string) => void;
  /** The attached file open in the workspace, which reads Showing. */
  currentFile?: string;
};

/** The conversation as one keyed node per item, for Narration's entries. Items with state of their own are components. */
export function conversationNodes({ items, instant = false, onStep, onOpenOutput, onOpenRun, current, currentRun, expanded, onOpenFile, currentFile }: Props): ReactNode[] {
  return items.map((item) => {
    switch (item.kind) {
      case "user":
        return <Ask key={item.key} turn={{ label: t.USER_LABEL, text: item.text, files: item.files }} onOpenFile={onOpenFile} showingFile={currentFile} />;
      case "text":
        return item.streaming ? (
          <StreamingText key={item.key} text={item.text} instant={instant} />
        ) : (
          <AgentText key={item.key} text={item.text} className="t-narration" />
        );
      case "notice":
        return <Notice key={item.key} lead={item.lead} rest={item.rest} tone={item.tone} />;
      case "steps":
        return <StepsGroup key={item.key} item={item} onStep={onStep} expanded={expanded} />;
      case "output":
        return (
          <OutputCard
            key={item.key}
            title={item.title}
            kindLabel={item.kindLabel}
            type={item.type}
            url={item.url}
            current={item.title === current}
            onOpen={() => onOpenOutput(item.title)}
          />
        );
      case "plan":
        return <Plan key={item.key} rows={item.rows} />;
      case "job":
        return (
          <div key={item.key} className={s.jobCard}>
            <JobCard inline={item.job} onOpenRun={onOpenRun} current={item.job.id === currentRun} />
          </div>
        );
      case "thinking":
        return (
          <div key={item.key} className={s.thinking} data-live>
            <span className={s.mark}>
              <span className="live-dot" />
            </span>
            <span className={s.label}>
              <Shimmer text={t.THINKING} />
            </span>
          </div>
        );
      case "closing":
        return (
          <p key={item.key} className={`${s.closing} t-body`}>
            {item.text}
          </p>
        );
    }
  });
}
