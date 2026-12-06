// The small pictures on output cards, drawn from the output's own data: where a map's sites lie, which table rows are
// chosen, and the shape of a chart's values.

import { isRule } from "./outputs/geo";
import type { MapData } from "./outputs/GeoMap";
import type { TableData } from "./outputs/table";

export const THUMB = { w: 64, h: 48, pad: 4 };

/** The map's sites fitted into the thumbnail, north up, or null when it has none. Rule shapes are left out. */
export function mapThumb(data: MapData): { x: number; y: number; chosen: boolean }[] | null {
  const style = data.style ?? {};
  const sites = data.features
    .filter((f) => !isRule(f, style))
    .flatMap((f) => {
      const chosen = !!(style.highlight && f.properties?.[style.highlight]);
      const g = f.geometry;
      const at = g?.type === "Point" ? [g.coordinates] : g?.type === "MultiPoint" ? g.coordinates : [];
      return at.map(([lon, lat]) => ({ lon, lat, chosen }));
    })
    .slice(0, 400);
  if (!sites.length) return null;
  const k = Math.cos((sites.reduce((a, p) => a + p.lat, 0) / sites.length) * (Math.PI / 180));
  const xs = sites.map((p) => p.lon * k);
  const ys = sites.map((p) => p.lat);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const w = THUMB.w - 2 * THUMB.pad;
  const h = THUMB.h - 2 * THUMB.pad;
  // a flat extent (one point, or points in a line) is scaled by the side it has
  const scale = Math.min(x1 > x0 ? w / (x1 - x0) : Infinity, y1 > y0 ? h / (y1 - y0) : Infinity);
  const s = Number.isFinite(scale) ? scale : 0;
  // the fitted extent is centred in the box
  const left = THUMB.pad + (w - (x1 - x0) * s) / 2;
  const top = THUMB.pad + (h - (y1 - y0) * s) / 2;
  return sites.map((p, i) => ({ x: left + (xs[i] - x0) * s, y: top + (y1 - ys[i]) * s, chosen: p.chosen }));
}

/** Whether each of the first five rows (fewer when the table is shorter) is ticked by the table's chosen column. */
export function tableThumb(table: TableData): boolean[] {
  const c = table.chosen ? table.columns.findIndex((col) => col.name === table.chosen) : -1;
  return table.rows.slice(0, 5).map((row) => c >= 0 && row[c] === true);
}

export type ChartThumb = { kind: "bars"; values: number[] } | { kind: "points"; points: { x: number; y: number }[] };

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Each value's place in the range from 0 to 1; when all are equal, each takes `flat`. */
function unit(vs: number[], flat: number) {
  const lo = Math.min(...vs);
  const hi = Math.max(...vs);
  return (v: number) => (hi === lo ? flat : (v - lo) / (hi - lo));
}

/**
 * A chart in small: a scatter's points (up to 400, both axes scaled to their range, a flat axis in the middle), or up to
 * 12 values as bars, each scaled to the range from 0 to 1. Null when nothing can be read.
 */
export function chartThumb(spec: unknown): ChartThumb | null {
  const read = chartData(spec as any);
  if (!read) return null;
  if (read.scatter) {
    const { x, y } = read.scatter;
    const pairs = x.flatMap((xv, i) => (finite(xv) && finite(y[i]) ? [[xv, y[i] as number]] : [])).slice(0, 400);
    if (!pairs.length) return null;
    const fx = unit(pairs.map((p) => p[0]), 0.5);
    const fy = unit(pairs.map((p) => p[1]), 0.5);
    return { kind: "points", points: pairs.map(([x, y]) => ({ x: fx(x), y: fy(y) })) };
  }
  const raw = read.values.filter(finite).slice(0, 12);
  if (!raw.length) return null;
  const f = unit(raw, 1);
  return { kind: "bars", values: raw.map(f) };
}

// a line chart reads best in small as its points, which trace each line
const SCATTER_MARKS = new Set(["point", "circle", "line"]);
const quantitative = (ch: any) => ch?.type === "quantitative" && typeof ch.field === "string";

/**
 * What a chart plots. A Plotly figure's first trace: its x and y when drawn as markers, else its y. A Vega-Lite view (or
 * its first layer, which inherits the view's data and channels) with inline or named data: x and y for a point, circle or line mark
 * with both quantitative, else the quantitative y field, else x.
 */
function chartData(spec: any): { values: unknown[]; scatter?: { x: unknown[]; y: unknown[] } } | undefined {
  if (!spec || typeof spec !== "object") return undefined;
  if (Array.isArray(spec.data)) {
    const t = spec.data[0];
    if (!Array.isArray(t?.y)) return undefined;
    return { values: t.y, scatter: t.mode === "markers" && Array.isArray(t.x) ? { x: t.x, y: t.y } : undefined };
  }
  const view = spec.layer?.[0] ?? spec;
  // inline values, or Altair's named dataset at the top of the spec
  const data = view.data ?? spec.data;
  const rows = data?.values ?? (typeof data?.name === "string" ? spec.datasets?.[data.name] : undefined);
  if (!Array.isArray(rows)) return undefined;
  const enc = { ...spec.encoding, ...view.encoding };
  const column = (ch: any) => rows.map((row) => row?.[ch.field]);
  const mark = view.mark ?? spec.mark;
  if (SCATTER_MARKS.has(typeof mark === "string" ? mark : mark?.type) && quantitative(enc.x) && quantitative(enc.y))
    return { values: column(enc.y), scatter: { x: column(enc.x), y: column(enc.y) } };
  const ch = [enc.y, enc.x].find(quantitative);
  return ch ? { values: column(ch) } : undefined;
}
