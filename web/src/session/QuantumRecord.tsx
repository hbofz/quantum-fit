import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import * as copy from "../copy";
import { figure } from "../format";
import { Frame } from "../ui/Frame";
import { plain } from "../ui/text";
import { bestCounts, cloudBatch, detuningAt, firstFocus, frame, mismatchKinds, pchip, placeNames, project, readingShape, shownRows, weightsUse } from "./record";
import s from "./QuantumRecord.module.css";
import type { QuantumRecordData } from "./types";

const t = copy.site.record;

type Point = [number, number];
type RunRecord = QuantumRecordData["record"];
/** The focused item, which every section shows, and how a row, point or atom sets it. */
type Focus = { focus: number; setFocus: (k: number) => void };

/** A share of a box as a CSS length: 0.5 is "50.000%". */
const cssPct = (v: number) => `${(v * 100).toFixed(3)}%`;
const segment = (a: Point, b: Point) => `M${a[0].toFixed(3)} ${a[1].toFixed(3)}L${b[0].toFixed(3)} ${b[1].toFixed(3)}`;
const hypot = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);
/** A plot's box keeps its aspect ratio, fits the panel width, and is never too tall. */
const box = (w: number, h: number) => ({ "--ar": w / h }) as CSSProperties;

/** A finished quantum run drawn as a record: which item is which atom, the conflicts, the register, the pulse and the readings. */
export function QuantumRecord({ data, title }: { data: QuantumRecordData; title: string }) {
  const [chosen, setFocus] = useState(() => firstFocus(data));
  // kept within the items, should the record change under it
  const focus = Math.max(0, Math.min(chosen, data.record.items.length - 1));
  const f = { focus, setFocus };
  const r = data.record;
  return (
    <Frame title={title}>
      <div className={s.record}>
        <Facts data={data} />
        <Atoms r={r} {...f} />
        <div className={s.pair} data-plotted={r.conflicts.coords ? "" : undefined}>
          <Conflicts r={r} {...f} />
          <Register r={r} {...f} />
        </div>
        <Pulse data={data} {...f} />
        <Readings r={r} atoms={data.atoms} {...f} />
      </div>
    </Frame>
  );
}

/** The run's facts line; a cloud batch's full id is the title of its words. */
function Facts({ data }: { data: QuantumRecordData }) {
  const batch = cloudBatch(data);
  const text = t.facts(data);
  const words = batch ? t.batch(batch) : "";
  return (
    <p className={`${s.facts} t-small`}>
      {words ? (
        <>
          {text.slice(0, -words.length)}
          <span title={batch!}>{words}</span>
        </>
      ) : (
        text
      )}
    </p>
  );
}

function Section({ title, facts, children }: { title: string; facts: (string | false | null)[]; children?: ReactNode }) {
  return (
    <section className={s.section} aria-label={title}>
      <div className={s.head}>
        <h4 className="t-title">{title}</h4>
        <span className={`${s.headFacts} t-small`}>{facts.filter(Boolean).join(", ")}</span>
      </div>
      {children}
    </section>
  );
}

function Key({ items }: { items: [ReactNode, string][] }) {
  return (
    <div className={`${s.key} t-caption`}>
      {items.map(([swatch, label]) => (
        <span key={label}>
          {swatch}
          {label}
        </span>
      ))}
    </div>
  );
}

const Line = ({ stroke, width = 1.5, dash, opacity, round }: { stroke: string; width?: number; dash?: string; opacity?: number; round?: boolean }) => (
  <svg width="22" height="8" aria-hidden="true">
    <path d={round ? "M2 4h18" : "M1 4h20"} stroke={stroke} strokeWidth={width} strokeDasharray={dash} strokeLinecap={round ? "round" : undefined} opacity={opacity} />
  </svg>
);

/** A conflict outside the blockade is dashed; a blockade with no conflict is dotted. */
const OUTSIDE_DASH = "4 3";
const UNWANTED_DASH = "0.1 3.5";

const Ring = ({ stroke, dash, fill = "none", fillOpacity, strokeOpacity }: { stroke: string; dash?: string; fill?: string; fillOpacity?: number; strokeOpacity?: number }) => (
  <svg width="14" height="14" aria-hidden="true">
    <circle cx="7" cy="7" r="6" fill={fill} fillOpacity={fillOpacity} stroke={stroke} strokeOpacity={strokeOpacity} strokeDasharray={dash} />
  </svg>
);

/* Atom assignment */

function Atoms({ r, focus, setFocus }: { r: RunRecord } & Focus) {
  const weighted = r.items.some((it) => it.weight != null);
  const top = Math.max(...r.items.map((it) => it.weight ?? 0)) || 1;
  return (
    <Section title={t.sections.atoms} facts={[t.itemsAsAtoms(r.items.length), weighted && t.weightFact(r.weight_label)]}>
      <div
        className={s.atoms}
        data-weighted={weighted || undefined}
        style={{ "--label-ch": Math.max(...r.items.map((it) => it.label.length)) } as CSSProperties}
      >
        {weighted ? (
          <div className={`${s.atomHead} t-caption`}>
            <span className={s.weightHead}>{t.weightHeader(r.weight_label)}</span>
          </div>
        ) : null}
        {r.items.map((it, k) => (
          <button
            key={it.id}
            type="button"
            className={s.atomRow}
            data-on={k === focus || undefined}
            onPointerEnter={() => setFocus(k)}
            onFocus={() => setFocus(k)}
          >
            <span className={`${s.atomId} id`}>{t.atom(it.atom)}</span>
            <span className={s.atomLabel} data-atom-label>
              {it.label}
            </span>
            {weighted ? (
              <>
                <span className={s.bar} data-atom-bar>
                  <i style={{ width: cssPct((it.weight ?? 0) / top) }} />
                </span>
                <span className={`${s.weight} num`}>{it.weight != null ? figure(it.weight) : ""}</span>
              </>
            ) : null}
          </button>
        ))}
      </div>
    </Section>
  );
}

/* Conflicts */

function Conflicts({ r, focus, setFocus }: { r: RunRecord } & Focus) {
  const { pairs, radius, geographic } = r.conflicts;
  const unit = geographic ? "km" : null;
  const index = new Map(r.items.map((it, k) => [it.id, k]));
  const plane = project(r);
  const label = r.items[focus].label;
  const facts = [t.pairs(pairs.length), radius != null && t.closer(radius, unit)];
  if (!plane) return <Section title={t.sections.conflicts} facts={facts} />;

  const xs = plane.map((p) => p[0]);
  const ys = plane.map((p) => p[1]);
  const span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)) || 1;
  const v = frame(plane, span * 0.1);
  const at = (k: number): Point => [v.x(plane[k]), v.y(plane[k])];
  const ends = pairs.map(([a, b]) => [index.get(a)!, index.get(b)!]);
  const path = (mine: boolean) =>
    ends
      .filter(([a, b]) => (a === focus || b === focus) === mine)
      .map(([a, b]) => segment(at(a), at(b)))
      .join("");
  return (
    <Section title={t.sections.conflicts} facts={facts}>
      <div className={s.plot} style={box(v.w, v.h)}>
        <svg viewBox={`0 0 ${v.w} ${v.h}`} preserveAspectRatio="none" aria-hidden="true">
          <path d={path(false)} fill="none" stroke="var(--line-strong)" strokeWidth="1.25" vectorEffect="non-scaling-stroke" />
          <path d={path(true)} fill="none" stroke="var(--decision)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
          {radius != null ? (
            <circle
              cx={at(focus)[0]}
              cy={at(focus)[1]}
              r={radius}
              fill="none"
              stroke="var(--decision)"
              strokeDasharray="3 3"
              vectorEffect="non-scaling-stroke"
            />
          ) : null}
        </svg>
        {r.items.map((it, k) => (
          <span
            key={it.id}
            className={`${s.node} data`}
            data-on={k === focus || undefined}
            data-left={at(k)[0] / v.w > 0.72 || undefined}
            style={{ left: cssPct(at(k)[0] / v.w), top: cssPct(at(k)[1] / v.h) }}
            onPointerEnter={() => setFocus(k)}
          >
            <i />
            <span>{it.label}</span>
          </span>
        ))}
      </div>
      <Key
        items={[
          [<Line key="a" stroke="var(--decision)" width={2} />, t.conflictsOf(label)],
          ...(radius != null ? [[<Ring key="b" stroke="var(--decision)" dash="2 2" />, t.around(radius, unit, label)] as [ReactNode, string]] : []),
          [<Line key="c" stroke="var(--line-strong)" width={1.25} />, t.otherConflicts],
        ]}
      />
    </Section>
  );
}

/* Register */

const GRID_UM = 5;
/** A register name's width per character at its 12 px size, bold when focused, with the halo around it. */
const NAME_CHAR_PX = 7.2;
const FOCUS_CHAR_PX = 7.6;
const HALO_PX = 3;

/** An element's inner width in pixels as it changes; 0 until measured. */
function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const watch = new ResizeObserver(() => setWidth(el.clientWidth));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  return [ref, width] as const;
}

function Register({ r, focus, setFocus }: { r: RunRecord } & Focus) {
  const reg = r.register;
  const atoms = reg.atoms_um;
  const index = new Map(r.items.map((it, k) => [it.id, k]));
  const label = r.items[focus].label;
  // the frame grows to whole grid squares, centred on the atoms, so the grid meets every edge
  const f = frame(atoms, 4);
  const w = Math.ceil(f.w / GRID_UM) * GRID_UM;
  const h = Math.ceil(f.h / GRID_UM) * GRID_UM;
  const at = (k: number): Point => [f.x(atoms[k]) + (w - f.w) / 2, f.y(atoms[k]) + (h - f.h) / 2];
  let grid = "";
  for (let u = GRID_UM; u < w; u += GRID_UM) grid += `M${u} 0V${h}`;
  for (let u = GRID_UM; u < h; u += GRID_UM) grid += `M0 ${u}H${w}`;
  const links = r.conflicts.pairs
    .map(([a, b]) => [index.get(a)!, index.get(b)!])
    .filter(([a, b]) => hypot(atoms[a], atoms[b]) < reg.blockade_um)
    .map(([a, b]) => segment(at(a), at(b)))
    .join("");
  const kinds = mismatchKinds(reg.mismatched);
  const draw = (pairs: typeof reg.mismatched) => pairs.map((m) => segment(at(index.get(m.a)!), at(index.get(m.b)!))).join("");
  const labelOf = (id: string) => r.items[index.get(id)!].label;
  // names are placed in screen pixels, so close atoms never hide each other's dots; until the plot is measured it is
  // taken at its largest
  const [plot, plotPx] = useWidth<HTMLDivElement>();
  const px = (plotPx || (420 * w) / h) / w;
  // the focused atom is named with its label, or by its index alone where the label has no room
  const names = atoms.map((_, k) => (k === focus ? [`${k + 1} ${r.items[k].label}`, `${k + 1}`] : [`${k + 1}`]));
  const places = placeNames(
    atoms.map((_, k) => [at(k)[0] * px, at(k)[1] * px]),
    names.map((forms, k) => forms.map((n) => n.length * (k === focus ? FOCUS_CHAR_PX : NAME_CHAR_PX) + HALO_PX)),
    focus,
    w * px,
  );
  return (
    <Section
      title={t.sections.register}
      facts={[
        t.layout(reg.method),
        reg.scale_um_per_unit != null && t.scale(reg.scale_um_per_unit, reg.unit),
        t.blockade(reg.blockade_um),
        t.mismatchedPairs(reg.mismatched.length),
      ]}
    >
      <div ref={plot} className={s.plot} style={box(w, h)}>
          <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden="true">
            <path d={grid} fill="none" stroke="var(--line)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
            <circle
              cx={at(focus)[0]}
              cy={at(focus)[1]}
              r={reg.blockade_um}
              fill="var(--quantum)"
              fillOpacity="0.09"
              stroke="var(--quantum)"
              strokeOpacity="0.45"
              vectorEffect="non-scaling-stroke"
            />
            <path d={links} fill="none" stroke="var(--quantum)" strokeWidth="1.5" opacity="0.6" vectorEffect="non-scaling-stroke" />
            <path d={draw(kinds.outside)} fill="none" stroke="var(--decision)" strokeWidth="1.75" strokeDasharray={OUTSIDE_DASH} vectorEffect="non-scaling-stroke" />
            <path
              d={draw(kinds.unwanted)}
              fill="none"
              stroke="var(--decision)"
              strokeWidth="2"
              strokeDasharray={UNWANTED_DASH}
              strokeLinecap="round"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
          {atoms.map((_, k) => (
            <span
              key={k}
              className={s.atom}
              data-on={k === focus || undefined}
              data-side={places[k]?.side ?? "right"}
              style={{ left: cssPct(at(k)[0] / w), top: cssPct(at(k)[1] / h) }}
              onPointerEnter={() => setFocus(k)}
            >
              <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
                {k === focus ? <circle cx="11" cy="11" r="8.5" fill="none" stroke="var(--quantum)" strokeOpacity="0.35" strokeWidth="3" /> : null}
                <circle cx="11" cy="11" r="5" fill="var(--quantum)" />
              </svg>
              {places[k] ? <span className={`${s.atomName} data num`}>{names[k][places[k]!.form]}</span> : null}
            </span>
          ))}
          <span className={s.scale} style={{ width: cssPct(GRID_UM / w) }}>
            <span className="t-caption num">{t.microns(GRID_UM)}</span>
          </span>
      </div>
      <Key
        items={[
          [<Ring key="a" stroke="var(--quantum)" fill="var(--quantum)" fillOpacity={0.12} strokeOpacity={0.5} />, t.blockadeAround(label)],
          [<Line key="b" stroke="var(--quantum)" opacity={0.6} />, t.blocking],
          ...(kinds.outside.length ? [[<Line key="c" stroke="var(--decision)" width={1.75} dash={OUTSIDE_DASH} />, t.conflictOutside] as [ReactNode, string]] : []),
          ...(kinds.unwanted.length ? [[<Line key="d" stroke="var(--decision)" width={2} dash={UNWANTED_DASH} round />, t.blockadeNoConflict] as [ReactNode, string]] : []),
        ]}
      />
      {reg.mismatched.length ? (
        <ul className={`${s.lines} t-small`}>
          {reg.mismatched.map((m) => (
            <li key={`${m.a} ${m.b}`}>{t.mismatch(m, labelOf(m.a), labelOf(m.b), reg.unit)}</li>
          ))}
        </ul>
      ) : null}
    </Section>
  );
}

/* Pulse */

const SAMPLES = 120;
const xs = Array.from({ length: SAMPLES + 1 }, (_, i) => i / SAMPLES);
/** A tick value: whole numbers from 100 up, one decimal below. */
const tick = (v: number) => figure(v, Math.abs(v) >= 100 ? 0 : 1);

function Pulse({ data, focus }: { data: QuantumRecordData } & Focus) {
  const p = data.record.pulse;
  const us = p.duration_ns / 1000;
  const amp = xs.map((x) => pchip(p.amplitude, x));
  const det = xs.map((x) => pchip(p.detuning, x));
  const local = weightsUse(data.facts) === "local" && p.local_weights ? xs.map((x) => detuningAt(p, focus, x)) : null;
  const peak = Math.max(...amp);
  const lo = Math.min(...det, ...(local ?? []));
  const hi = Math.max(...det, ...(local ?? []), 0);
  const label = data.record.items[focus].label;
  return (
    <Section
      title={t.sections.pulse}
      facts={[
        t.pulseLength(us),
        t.peak(peak),
        t.detuningRange(Math.min(...det), Math.max(...det)),
        p.local_depth != null && t.localDepth(p.local_depth),
      ]}
    >
      <div className={s.pulse}>
        <Trace caption={t.amplitudeAxis} lines={[{ values: amp, fill: true }]} lo={0} hi={peak} ticks={[peak, 0]} />
        <Trace
          caption={t.detuningAxis}
          lines={[{ values: det }, ...(local ? [{ values: local, local: true }] : [])]}
          lo={lo}
          hi={hi}
          ticks={[0, lo, hi]}
          zero
        />
        <div className={`${s.time} t-caption num`}>
          {Array.from({ length: Math.floor(us) + 1 }, (_, i) => (
            <span key={i} style={{ left: cssPct(i / us) }} data-end={i === 0 ? "start" : i === us ? "end" : undefined}>
              {i === 0 || i === Math.floor(us) ? t.micros(i) : figure(i)}
            </span>
          ))}
        </div>
      </div>
      <Key
        items={[
          [<Line key="a" stroke="var(--quantum)" width={2} />, t.everyAtom],
          ...(local ? [[<Line key="b" stroke="var(--decision)" dash="4 3" />, t.localOf(label)] as [ReactNode, string]] : []),
        ]}
      />
      {data.facts.statements.length ? (
        <div className={`${s.lines} t-small`}>
          {data.facts.statements.map((x, i) => (
            <p key={i}>{plain(x)}</p>
          ))}
        </div>
      ) : null}
    </Section>
  );
}

const W = 600;
const H = 100;
/** The trace's drawn height in pixels (.trace in the stylesheet) and the least room between two tick labels. */
const TRACE_PX = 96;
const TICK_GAP_PX = 20;

function Trace({
  caption,
  lines,
  lo,
  hi,
  ticks,
  zero,
}: {
  caption: string;
  lines: { values: number[]; fill?: boolean; local?: boolean }[];
  lo: number;
  hi: number;
  ticks: number[];
  zero?: boolean;
}) {
  const y = (v: number) => 4 + ((hi - v) / (hi - lo || 1)) * (H - 8);
  // ticks come in order of importance; one that would crowd a label already kept is left out
  const shown = ticks.reduce<number[]>((kept, v) => (kept.every((k) => (Math.abs(y(v) - y(k)) / H) * TRACE_PX >= TICK_GAP_PX) ? [...kept, v] : kept), []);
  const d = (values: number[]) => values.map((v, i) => `${i ? "L" : "M"}${((i / SAMPLES) * W).toFixed(2)} ${y(v).toFixed(2)}`).join("");
  return (
    <>
      <span className={`${s.caption} t-caption`}>{caption}</span>
      <div className={`${s.ticks} t-caption num`}>
        {shown.map((v) => (
          <span key={v} style={{ top: cssPct(y(v) / H) }}>
            {tick(v)}
          </span>
        ))}
      </div>
      <div className={s.trace}>
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
          {zero ? <path d={`M0 ${y(0)}H${W}`} fill="none" stroke="var(--line-strong)" strokeWidth="1" vectorEffect="non-scaling-stroke" /> : null}
          {lines.map((l, i) =>
            l.local ? (
              <path key={i} d={d(l.values)} fill="none" stroke="var(--decision)" strokeWidth="1.5" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />
            ) : (
              <g key={i}>
                {l.fill ? <path d={`${d(l.values)}L${W} ${y(lo)}L0 ${y(lo)}Z`} fill="var(--quantum)" fillOpacity="0.12" stroke="none" /> : null}
                <path d={d(l.values)} fill="none" stroke="var(--quantum)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
              </g>
            ),
          )}
        </svg>
      </div>
    </>
  );
}

/* Bitstrings */

function Readings({ r, atoms, focus }: { r: RunRecord; atoms: number } & Focus) {
  const rd = r.readings;
  const shape = readingShape(atoms);
  const rows = shownRows(rd);
  const most = rows[0]?.row.count || 1;
  // bars against the most frequent row say nothing when every row was seen as often
  const bars = rows.some(({ row }) => row.count !== most);
  const weighted = r.items.some((it) => it.weight != null);
  const labels = new Map(r.items.map((it) => [it.id, it.label]));
  const names = (ids: string[]) => ids.map((id) => labels.get(id) ?? id);
  const bestRead = bestCounts(rd);
  return (
    <Section title={t.sections.readings} facts={[t.readingsFacts(rd, rows.filter((x) => !x.pinned).length)]}>
      <div className={s.tableWrap}>
        <table className={`table ${s.readings}`} data-shape={shape}>
          <thead>
            <tr>
              <th>{t.reading}</th>
              <th>{t.seenHeader}</th>
              <th className="num">{t.scoreHeader(r.weight_label, weighted)}</th>
              <th>{t.check}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ row, best, pinned }) => (
              <tr key={row.bits} data-best={best || undefined} data-pinned={pinned || undefined}>
                <td>
                  {shape === "bits" ? (
                    <span className={s.bits} aria-label={row.bits}>
                      {[...row.bits].map((b, k) => (
                        <span key={k} className="id" data-one={b === "1" || undefined} data-on={k === focus || undefined}>
                          {b}
                        </span>
                      ))}
                    </span>
                  ) : (
                    names(row.chosen).join(", ")
                  )}
                </td>
                <td>
                  <span className={s.seen}>
                    {bars ? (
                      <span className={s.seenBar}>
                        <i style={{ width: cssPct(row.count / most) }} />
                      </span>
                    ) : null}
                    <span className="num">{t.seen(row.count, rd.shots)}</span>
                  </span>
                </td>
                <td className="num">{figure(row.score)}</td>
                <td>
                  <span className={s.check} data-kept={row.kept || undefined}>
                    {row.kept ? t.kept : t.repaired(names(row.closed))}
                  </span>
                  {best ? <span className={s.best}>{t.best}</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className={s.figures}>
        <div>
          <span className="t-figure num">{figure(rd.best.score)}</span>
          <span className="t-caption">{t.bestSeen(bestRead.after, bestRead.measured)}</span>
        </div>
        <div>
          <span className="t-figure num">{t.feasible(rd.feasible, rd.shots)}</span>
          <span className="t-caption">{t.feasibleLabel}</span>
        </div>
        <div>
          <span className="t-figure num">{figure(rd.random_best)}</span>
          <span className="t-caption">{t.randomBest(rd.random_shots)}</span>
        </div>
      </div>
    </Section>
  );
}
