// The geometry and arithmetic behind a quantum run's record: the pulse as the device plays it, the problem's plane
// and the register as drawn, and which readings are the best one.

import type { QuantumRecordData } from "./types";

type RunRecord = QuantumRecordData["record"];
type Pulse = RunRecord["pulse"];
type Point = [number, number];

/** Above this many atoms a reading is listed by the items it chose instead of bit by bit. */
export const READING_BITS_MAX = 24;
/** The most frequent readings shown in the table. */
export const READINGS_SHOWN = 12;

const EARTH_RADIUS_KM = 6371;

/** The end slope of a monotone cubic from the two nearest secant slopes, as scipy's PchipInterpolator sets it. */
function endSlope(d0: number, d1: number) {
  const m = (3 * d0 - d1) / 2;
  if (m * d0 <= 0) return 0;
  return d0 * d1 < 0 && Math.abs(m) > Math.abs(3 * d0) ? 3 * d0 : m;
}

/**
 * The monotone cubic through `values` at evenly spaced knots on [0, 1], read at x: the interpolation Pulser's
 * InterpolatedWaveform plays (scipy's PchipInterpolator).
 */
export function pchip(values: number[], x: number): number {
  const n = values.length;
  if (n === 1) return values[0];
  const h = 1 / (n - 1);
  const d = values.slice(1).map((v, k) => (v - values[k]) / h);
  const m = values.map((_, k) => {
    if (n === 2) return d[0];
    if (k === 0) return endSlope(d[0], d[1]);
    if (k === n - 1) return endSlope(d[n - 2], d[n - 3]);
    return d[k - 1] * d[k] > 0 ? 2 / (1 / d[k - 1] + 1 / d[k]) : 0;
  });
  const k = Math.min(Math.max(Math.floor(x / h), 0), n - 2);
  const t = (x - k * h) / h;
  const t2 = t * t;
  const t3 = t2 * t;
  return (
    (2 * t3 - 3 * t2 + 1) * values[k] + (t3 - 2 * t2 + t) * h * m[k] + (-2 * t3 + 3 * t2) * values[k + 1] + (t3 - t2) * h * m[k + 1]
  );
}

/**
 * The items' coordinates in item order on a plane with y pointing north, or null without coordinates. Latitude and
 * longitude are projected to km about their centroid, as the server's geometric layout does.
 */
export function project(r: RunRecord): Point[] | null {
  const { coords, geographic } = r.conflicts;
  if (!coords) return null;
  const xy = r.items.map((it) => coords[it.id]);
  if (!geographic) return xy.map(([x, y]) => [x, y]);
  const lat0 = xy.reduce((s, c) => s + c[0], 0) / xy.length;
  const lon0 = xy.reduce((s, c) => s + c[1], 0) / xy.length;
  const k = (EARTH_RADIUS_KM * Math.PI) / 180;
  const c = Math.cos((lat0 * Math.PI) / 180);
  return xy.map(([lat, lon]) => [(lon - lon0) * k * c, (lat - lat0) * k]);
}

/** A view box holding every point with `pad` round it, y flipped for the screen. */
export function frame(points: Point[], pad: number) {
  const xs = points.map((p) => p[0]);
  const ys = points.map((p) => p[1]);
  const x0 = Math.min(...xs) - pad;
  const y1 = Math.max(...ys) + pad;
  return {
    x: (p: Point) => p[0] - x0,
    y: (p: Point) => y1 - p[1],
    w: Math.max(...xs) + pad - x0,
    h: y1 - (Math.min(...ys) - pad),
  };
}

/** The detuning one atom sees at x in [0, 1]: the global pulse, less its local weight's share of the local ramp. */
export function detuningAt(pulse: Pulse, atom: number, x: number): number {
  const global = pchip(pulse.detuning, x);
  return pulse.local_depth != null && pulse.local_weights ? global - pulse.local_weights[atom] * pulse.local_depth * x : global;
}

/** How the run used the problem's weights. */
export function weightsUse(facts: QuantumRecordData["facts"]): "local" | "after" | "none" {
  return facts.weights_used_in_quantum_run ? "local" : facts.weights_in_problem ? "after" : "none";
}

export const readingShape = (atoms: number): "bits" | "list" => (atoms > READING_BITS_MAX ? "list" : "bits");

/** Which rows, once repaired, are the best reading. */
export function bestRows(rows: RunRecord["readings"]["rows"], best: RunRecord["readings"]["best"]): boolean[] {
  const key = (items: string[]) => [...items].sort().join("\n");
  const want = key(best.items);
  return rows.map((r) => key(r.items) === want);
}

/**
 * How often the best set was read: `after` counts every reading that became it once conflicting items were dropped;
 * `measured` counts the readings that were already it and kept the rule, or is null when the rows do not hold every
 * reading, so the ones left out could include more.
 */
export function bestCounts(readings: RunRecord["readings"]): { after: number; measured: number | null } {
  const held = readings.rows.reduce((n, r) => n + r.count, 0);
  if (held < readings.shots) return { after: readings.best.count, measured: null };
  const best = bestRows(readings.rows, readings.best);
  const measured = readings.rows.reduce((n, r, i) => (best[i] && r.kept ? n + r.count : n), 0);
  return { after: readings.best.count, measured };
}

/**
 * The register's mismatched pairs by kind: a conflict whose atoms sit outside the blockade, and atoms inside the
 * blockade whose items do not conflict.
 */
export function mismatchKinds(mismatched: RunRecord["register"]["mismatched"]) {
  return { outside: mismatched.filter((m) => m.conflict), unwanted: mismatched.filter((m) => !m.conflict) };
}

/** The cloud batch a run went out in, or null for a run on this server. */
export const cloudBatch = (d: QuantumRecordData): string | null => (d.batch_id && !d.batch_id.startsWith("local-") ? d.batch_id : null);

/**
 * The most frequent readings, then, when none of them is the best reading but some row is, the most frequent row
 * that is, pinned after them.
 */
export function shownRows(readings: RunRecord["readings"]) {
  const sorted = [...readings.rows].sort((a, b) => b.count - a.count || b.score - a.score);
  const best = bestRows(sorted, readings.best);
  const shown = sorted.slice(0, READINGS_SHOWN).map((row, i) => ({ row, best: best[i], pinned: false }));
  const first = best.indexOf(true);
  if (first >= READINGS_SHOWN) shown.push({ row: sorted[first], best: true, pinned: true });
  return shown;
}

/** The item focused first: for a run weighted through local detuning, the first with a local weight, so its own
 * detuning shows apart from the global one; otherwise the first item. */
export function firstFocus(d: QuantumRecordData): number {
  const w = d.record.pulse.local_weights;
  return weightsUse(d.facts) === "local" && w ? Math.max(0, w.findIndex((x) => x > 0)) : 0;
}

/** Where an atom's name sits in the register, beside its dot, and which of its forms it takes; null for none. */
export type NameSide = "right" | "left" | "above" | "below";
export type NamePlace = { side: NameSide; form: number } | null;

/** Pixel sizes of the register's marks, as the stylesheet draws them. */
const DOT_PX = 6; // a dot's radius with a pixel to spare
const RING_PX = 10; // the focused atom's ring
const NAME_GAP_PX = 7; // from a dot's centre to a name beside it
const NAME_HALF_PX = 6; // half a name's height, its digits and their halo
const NAME_RISE_PX = 13; // from a dot's centre to the middle of a name above or below it

type Box = [number, number, number, number];
const overlaps = (a: Box, b: Box) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];

/**
 * Places the atoms' names so that none covers a dot or another name or leaves the plot. Each atom offers its name's
 * forms as widths, longest first (the focused atom's index and label, then its index alone). Each atom tries its
 * preferred side (the right, or the left past three quarters of the width), then the other; the focused atom is named
 * first and also tries above and below. An atom with no clear place goes unnamed, the focused one too in the rare
 * cluster too tight for even its index, as a name must never hide an atom; its ring and the key still name it.
 * `points` are the dots' centres in pixels across a plot `plotW` wide.
 */
export function placeNames(points: Point[], forms: number[][], focus: number, plotW: number): NamePlace[] {
  const dots = points.map(([x, y], k): Box => {
    const r = k === focus ? RING_PX : DOT_PX;
    return [x - r, y - r, x + r, y + r];
  });
  const placed: Box[] = [];
  const places: NamePlace[] = points.map(() => null);
  const boxOf = (k: number, { side, form }: NonNullable<NamePlace>): Box => {
    const [x, y] = points[k];
    const width = forms[k][form];
    const x0 = side === "right" ? x + NAME_GAP_PX : side === "left" ? x - NAME_GAP_PX - width : x - width / 2;
    const y0 = side === "above" ? y - NAME_RISE_PX : side === "below" ? y + NAME_RISE_PX : y;
    return [x0, y0 - NAME_HALF_PX, x0 + width, y0 + NAME_HALF_PX];
  };
  const clear = (k: number, b: Box) =>
    b[0] >= 0 && b[2] <= plotW && dots.every((d, j) => j === k || !overlaps(b, d)) && placed.every((p) => !overlaps(b, p));
  const place = (k: number) => {
    const sides: NameSide[] = points[k][0] / plotW > 0.75 ? ["left", "right"] : ["right", "left"];
    if (k === focus) sides.push("above", "below");
    const tries = forms[k].flatMap((_, form) => sides.map((side) => ({ side, form })));
    const at = tries.find((p) => clear(k, boxOf(k, p)));
    if (!at) return;
    places[k] = at;
    placed.push(boxOf(k, at));
  };
  place(focus);
  for (const k of points.keys()) if (k !== focus) place(k);
  return places;
}
