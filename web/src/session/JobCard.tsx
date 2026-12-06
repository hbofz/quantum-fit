import * as copy from "../copy";
import { Arrow, Check } from "../ui/glyphs";
import { plain } from "../ui/text";
import s from "./Shell.module.css";
import card from "./JobCard.module.css";
import { runNumber, selectJobCard, type JobView, type RunRow } from "./select";
import type { QJob } from "./types";

const t = copy.site;

/** The state's mark: the live dot while it waits or runs, a check once done; a run that failed is said in words alone. */
function Mark({ state }: { state: QJob["state"] }) {
  if (state === "done") return <Check width={14} height={14} />;
  if (state === "failed") return null;
  return <span className="live-dot" />;
}

/** The atom pitch and height of an atom strip, in pixels. */
const PITCH = 9;
const HEIGHT = 8;

/** One circle per atom: filled cobalt once done, faint while live, hollow grey for a run that failed. */
export function AtomStrip({ atoms, look }: { atoms: number; look: RunRow["look"] }) {
  const width = atoms * PITCH;
  return (
    <svg className={card.atoms} data-look={look} width={width} height={HEIGHT} viewBox={`0 0 ${width} ${HEIGHT}`} aria-hidden="true">
      {Array.from({ length: atoms }, (_, i) => (
        <circle key={i} cx={i * PITCH + 3} cy={HEIGHT / 2} r={look === "failed" ? 2.5 : 3} />
      ))}
    </svg>
  );
}

type Props = {
  job: QJob;
  /** Seconds since the epoch, so a running job's elapsed time counts on. */
  now: number;
};

/** The card standing in the conversation, from the run's words as the conversation has them; `current` while the Quantum tab shows its run. */
type Inline = { inline: JobView; onOpenRun: (jobId: string) => void; current?: boolean };

/**
 * A quantum run in words: where it runs, its size, its state, how long it has taken and how long such runs take. In
 * the inspector, with the run's statements, embedding, layout check and FRESNEL reasons; in the conversation, with its
 * stage on a four-part track.
 */
export function JobCard(props: Props | Inline) {
  if ("inline" in props) return <InlineCard job={props.inline} onOpenRun={props.onOpenRun} current={!!props.current} />;
  const { job, now } = props;
  const c = selectJobCard(job, now);
  const body = (
    <>
      <span className={s.jobHead}>
        <span className={s.jobTitle}>{c.title}</span>
        <span className={`${s.jobState} t-small`} data-state={job.state}>
          <Mark state={job.state} />
          {c.state}
        </span>
      </span>
      <span className={`${s.jobLine} t-small`}>{c.backend}</span>
      <span className={`${s.jobLine} t-small`}>
        {c.atoms}, {c.shots}
      </span>
      <span className={`${s.jobTimes} t-small`}>
        <span>
          {c.elapsed ? (
            <>
              {t.inspector.elapsed} <span className="num">{c.elapsed}</span>
            </>
          ) : null}
        </span>
        <span className={s.jobExpected}>{c.expected}</span>
      </span>
      {c.error ? <span className={`${s.jobError} t-small`}>{plain(c.error)}</span> : null}
    </>
  );
  const f = job.facts;
  return (
    <div className={s.jobFull}>
      {body}
      {f ? (
        <div className={`${s.jobFacts} t-small`}>
          {f.statements.length ? (
            <section>
              <h4 className="t-caption">{t.inspector.statements}</h4>
              <ul>
                {f.statements.map((x, i) => (
                  <li key={i}>{plain(x)}</li>
                ))}
              </ul>
            </section>
          ) : null}
          <p>{t.inspector.embedding(f.embedding)}</p>
          <p>{t.inspector.mismatches(f.mismatches)}</p>
          {job.result?.best_nodes?.length ? <p>{t.inspector.best(job.result.best_nodes)}</p> : null}
          {f.fresnel_check.length ? (
            <section>
              <h4 className="t-caption">{t.inspector.fresnel}</h4>
              <ul>
                {f.fresnel_check.map((x, i) => (
                  <li key={i}>{plain(x.charAt(0).toUpperCase() + x.slice(1))}</li>
                ))}
              </ul>
            </section>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/**
 * Prepared, queued, running, results: the stages before the current one filled, the current one filled and fading
 * while the run is live, or hollow when it failed; all filled once done. The title's box is stretched over the card,
 * so the whole card opens the run in the Quantum tab.
 */
function InlineCard({ job, onOpenRun, current }: { job: JobView; onOpenRun: (jobId: string) => void; current: boolean }) {
  const done = job.stage === 3 && !job.failed;
  const segment = (i: number) => (done || i < job.stage ? "done" : i === job.stage ? (job.failed ? "failed" : "live") : undefined);
  return (
    <div className={card.job} role="group" aria-label={job.title}>
      <div className={card.jobHead}>
        <button
          type="button"
          className={card.jobTitle}
          aria-label={current ? job.title : t.quantum.open(runNumber(job.id))}
          aria-current={current || undefined}
          onClick={() => onOpenRun(job.id)}
        >
          {job.title}
        </button>
        <span className={`${card.jobState} t-caption`}>
          {job.state}
          {job.elapsed ? <span className="id num">{job.elapsed}</span> : null}
        </span>
      </div>
      {current ? (
        <span className={`${card.showing} t-small`}>{t.card.showing}</span>
      ) : (
        <span className={`${card.open} t-small`}>
          {t.card.open}
          <Arrow />
        </span>
      )}
      {job.backend ? <p className={`${card.jobLine} t-caption`}>{job.backend}</p> : null}
      <p className={`${card.jobLine} t-caption`}>{job.line}</p>
      <AtomStrip atoms={job.atomCount} look={job.look} />
      <div className={card.track} aria-hidden="true">
        {job.stages.map((name, i) => (
          <span key={name} className={card.segment} data-state={segment(i)} />
        ))}
      </div>
      <ol className={`${card.stages} t-caption`}>
        {job.stages.map((name, i) => (
          <li key={name} aria-current={i === job.stage ? "step" : undefined}>
            {name}
          </li>
        ))}
      </ol>
      {job.error ? <p className={`${card.error} t-small`}>{plain(job.error)}</p> : null}
      {done && job.statements.length ? (
        <div className={`${card.statements} t-small`}>
          {job.statements.map((x, i) => (
            <p key={i}>{plain(x)}</p>
          ))}
        </div>
      ) : null}
    </div>
  );
}
