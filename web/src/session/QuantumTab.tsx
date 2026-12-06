import { useRef, type KeyboardEvent } from "react";
import * as copy from "../copy";
import { Frame } from "../ui/Frame";
import { Chevron } from "../ui/glyphs";
import { plain } from "../ui/text";
import { useSheetFocus } from "./focus";
import s from "./Shell.module.css";
import { AtomStrip } from "./JobCard";
import q from "./QuantumTab.module.css";
import { QuantumRecord } from "./QuantumRecord";
import type { RunRow } from "./select";
import type { QuantumRecordData } from "./types";

const t = copy.site;

type Props = {
  runs: RunRow[];
  selected: string;
  onSelect: (id: string) => void;
  records: Record<string, QuantumRecordData>;
  /** Given on a phone, where the tab opens as a full-screen sheet. */
  onBack?: () => void;
};

/**
 * Every quantum run of the session: a list with each run's state in words, its engine and its atoms, and below it the
 * chosen run's record, or, for a run without one, what is known of it.
 */
export function QuantumTab({ runs, selected, onSelect, records, onBack }: Props) {
  const list = useRef<HTMLDivElement>(null);
  const sheet = useSheetFocus<HTMLDivElement>(!!onBack);
  const run = runs.find((r) => r.id === selected) ?? runs[0];
  const record = run && records[run.id];

  /** The arrows, Home and End move the choice, one stop in the Tab order, and the focus follows it. */
  const move = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = runs.indexOf(run);
    const at = ({ ArrowUp: i - 1, ArrowLeft: i - 1, ArrowDown: i + 1, ArrowRight: i + 1, Home: 0, End: runs.length - 1 } as Record<string, number>)[e.key];
    const to = at === undefined ? undefined : runs[at];
    if (!to || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    onSelect(to.id);
    list.current?.querySelector<HTMLElement>(`[data-run="${to.id}"]`)?.focus();
  };

  const tab = (
    <div className={q.tab}>
      <div className={q.runs}>
        <p className={`${q.caption} t-caption`}>{t.quantum.runs}</p>
        <div ref={list} className={q.list} role="listbox" aria-label={t.quantum.listLabel} onKeyDown={move}>
          {runs.map((r) => (
            <button
              key={r.id}
              type="button"
              role="option"
              className={q.run}
              data-run={r.id}
              aria-selected={r === run}
              tabIndex={r === run ? 0 : -1}
              onClick={() => onSelect(r.id)}
            >
              <span className={q.runHead}>
                <span className={q.runTitle}>{r.title}</span>
                <span className={`${q.status} t-caption`} data-look={r.look}>
                  {r.status}
                </span>
              </span>
              <span className={`${q.engine} t-small`}>{r.engine}</span>
              <AtomStrip atoms={r.atoms} look={r.look} />
            </button>
          ))}
        </div>
      </div>
      {run ? (
        <div className={s.pane}>
          {record ? (
            <QuantumRecord key={run.id} data={record} title={t.jobTitle(run.id)} />
          ) : (
            <Frame title={t.jobTitle(run.id)}>
              <div className={q.detail}>
                <p className="t-body">{run.status}</p>
                <p className={`${q.engine} t-small`}>{run.engine}</p>
                {run.error ? <p className={`${q.error} t-small`}>{plain(run.error)}</p> : null}
                <AtomStrip atoms={run.atoms} look={run.look} />
              </div>
            </Frame>
          )}
        </div>
      ) : null}
    </div>
  );
  if (!onBack) return tab;
  return (
    <div ref={sheet} className={s.sheet} role="dialog" aria-modal="true" aria-label={t.quantum.title}>
      <div className={s.sheetBar}>
        <button type="button" className={`btn small quiet ${s.back}`} onClick={onBack}>
          <Chevron />
          {t.workspace.back}
        </button>
      </div>
      {tab}
    </div>
  );
}
