import { useEffect, useState, type ReactNode } from "react";
import * as copy from "../copy";
import { Arrow, DocumentLines, FileSheet, Page, Picture } from "../ui/glyphs";
import s from "./OutputCard.module.css";
import { chartThumb, mapThumb, tableThumb, THUMB } from "./thumb";
import type { OutputType } from "./types";

type Props = { title: string; kindLabel: string; type: OutputType; url: string; current: boolean; onOpen: () => void };

/** A published output in the conversation: a small picture of it, what it is, its title, and the way into it. */
export function OutputCard({ title, kindLabel, type, url, current, onOpen }: Props) {
  return (
    <div className={s.card} data-output-card>
      <Thumb key={url} type={type} url={url} />
      <span className={s.text}>
        <span className={s.kind}>{kindLabel}</span>
        {/* the title's box is stretched over the card, so the whole card opens the output */}
        <button type="button" className={s.title} aria-label={current ? title : copy.openTab(title)} aria-current={current || undefined} onClick={onOpen}>
          {title}
        </button>
      </span>
      {current ? (
        <span className={s.showing}>{copy.site.card.showing}</span>
      ) : (
        <span className={s.open}>
          {copy.site.card.open}
          <Arrow />
        </span>
      )}
    </div>
  );
}

const GLYPHS: Record<OutputType, typeof Page> = {
  map: Picture,
  chart: Picture,
  image: Picture,
  table: FileSheet,
  file: FileSheet,
  document: DocumentLines,
  html: Page,
};

const DRAWN = new Set<OutputType>(["map", "table", "chart"]);

/** The output drawn small from its published data, or its type's glyph where there is no cheap picture or the data cannot be read. */
function Thumb({ type, url }: { type: OutputType; url: string }) {
  const [picture, setPicture] = useState<ReactNode | null | undefined>(DRAWN.has(type) ? undefined : null);

  useEffect(() => {
    if (!DRAWN.has(type)) return;
    let gone = false;
    fetch(url)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.statusText))))
      .then((data) => gone || setPicture(draw(type, data)))
      .catch(() => gone || setPicture(null));
    return () => void (gone = true);
  }, [type, url]);

  const Glyph = GLYPHS[type];
  return (
    <span className={s.thumb} data-type={type} data-thumb data-thumb-ready={picture !== undefined || undefined} aria-hidden="true">
      {picture === null ? <Glyph className={s.glyph} /> : picture}
    </span>
  );
}

/** The lengths of the two columns' text in each table row. */
const CELLS = [
  [28, 20, 25, 30, 22],
  [9, 11, 8, 10, 9],
];

/** The SVG for one output's data, or null when there is nothing to draw. */
function draw(type: OutputType, data: any): ReactNode | null {
  const svg = (children: ReactNode) => (
    <svg width={THUMB.w} height={THUMB.h} viewBox={`0 0 ${THUMB.w} ${THUMB.h}`}>
      {children}
    </svg>
  );
  if (type === "map") {
    const points = data?.type === "FeatureCollection" && Array.isArray(data.features) ? mapThumb(data) : null;
    if (!points) return null;
    // the chosen are drawn last, so they sit on top
    const ordered = [...points.filter((p) => !p.chosen), ...points.filter((p) => p.chosen)];
    return svg(ordered.map((p, i) => (p.chosen ? <circle key={i} className={s.chosen} cx={p.x} cy={p.y} r={2.5} /> : <circle key={i} className={s.site} cx={p.x} cy={p.y} r={1.5} />)));
  }
  if (type === "table") {
    if (!Array.isArray(data?.columns) || !Array.isArray(data?.rows)) return null;
    const ticked = tableThumb(data);
    const rows = ticked.map((_, i) => i);
    return svg(
      <>
        <path className={s.head} d="M13 4.5h22M48 4.5h11" />
        <path className={s.rule} d={rows.map((i) => `M0 ${8.5 + 8 * i}h${THUMB.w}`).join("")} />
        <path className={s.cell} d={rows.map((i) => `M13 ${12.5 + 8 * i}h${CELLS[0][i]}M48 ${12.5 + 8 * i}h${CELLS[1][i]}`).join("")} />
        <path className={s.tick} d={rows.filter((i) => ticked[i]).map((i) => `M3 ${12.5 + 8 * i}l2 2 4-4.5`).join("")} />
      </>,
    );
  }
  const chart = chartThumb(data);
  if (!chart) return null;
  const wide = THUMB.w - 2 * THUMB.pad;
  const tall = THUMB.h - 2 * THUMB.pad;
  const base = THUMB.h - THUMB.pad;
  if (chart.kind === "points")
    return svg(chart.points.map((p, i) => <circle key={i} className={s.dot} cx={THUMB.pad + p.x * wide} cy={base - p.y * tall} r={1.5} />));
  const bars = chart.values;
  const slot = wide / bars.length;
  return svg(
    bars.map((v, i) => {
      const h = Math.max(1, v * tall);
      return <rect key={i} className={s.bar} x={THUMB.pad + i * slot + slot * 0.2} y={base - h} width={slot * 0.6} height={h} />;
    }),
  );
}
