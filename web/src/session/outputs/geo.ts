// The extent of a published map, the view that fits its answer, its key and hover text, and the MapLibre expressions
// that colour and size its features by a property.

import type { Feature, FeatureCollection, Geometry, Position } from "geojson";
import type { ExpressionSpecification } from "maplibre-gl";
import { outputCopy } from "../../copy";
import { km } from "../../format";
import type { MapData, MapStyle } from "./GeoMap";

/** Up to this many distinct values get a colour each; more numbers run along a ramp. */
const CATEGORIES = 5;

function positions(g: Geometry | null): Position[] {
  if (!g) return [];
  switch (g.type) {
    case "Point":
      return [g.coordinates];
    case "MultiPoint":
    case "LineString":
      return g.coordinates;
    case "MultiLineString":
    case "Polygon":
      return g.coordinates.flat();
    case "MultiPolygon":
      return g.coordinates.flat(2);
    case "GeometryCollection":
      return g.geometries.flatMap(positions);
  }
}

/** [west, south, east, north] around every feature, or null when none has a location. */
export function boundsOf(fc: FeatureCollection): [number, number, number, number] | null {
  let b: [number, number, number, number] | null = null;
  for (const f of fc.features)
    for (const [x, y] of positions(f.geometry))
      b = b ? [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)] : [x, y, x, y];
  return b;
}

const valuesOf = (fc: FeatureCollection, property: string) =>
  fc.features.map((f) => f.properties?.[property]).filter((v) => v !== null && v !== undefined);

/** The distinct values of a property in the order they first appear. */
export const categoriesOf = (fc: FeatureCollection, property: string) => [...new Set(valuesOf(fc, property).map(String))];

/** The smallest and largest number a property holds, or null when it holds fewer than one number. */
export function rangeOf(fc: FeatureCollection, property: string): [number, number] | null {
  const nums = valuesOf(fc, property).filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  return nums.length ? [Math.min(...nums), Math.max(...nums)] : null;
}

/** Whether colorScale colours this property by category rather than along a ramp. */
export function isCategorical(fc: FeatureCollection, property: string) {
  return categoriesOf(fc, property).length <= CATEGORIES || !valuesOf(fc, property).every((v) => typeof v === "number");
}

/**
 * Colour by a property: up to five distinct values each take the next palette colour; more numbers run from the
 * second palette colour (low) to the first (high). With more than five text values, the first four keep their own
 * colours and the rest share the fifth.
 */
export function colorScale(fc: FeatureCollection, property: string, palette: string[]): ExpressionSpecification {
  const range = rangeOf(fc, property);
  if (!isCategorical(fc, property) && range) {
    const [lo, hi] = range[0] === range[1] ? [range[0], range[0] + 1] : range;
    return ["interpolate", ["linear"], ["to-number", ["get", property], lo], lo, palette[1], hi, palette[0]];
  }
  const values = categoriesOf(fc, property);
  if (!values.length) return ["to-color", palette[0]];
  const own = values.length <= CATEGORIES ? values : values.slice(0, CATEGORIES - 1);
  const pairs = own.flatMap((v, i) => [v, palette[i]]);
  return ["match", ["to-string", ["get", property]], ...pairs, palette[CATEGORIES - 1]] as ExpressionSpecification;
}

/** A circle radius from 4 px at a property's smallest number to 14 px at its largest. */
export function sizeScale(fc: FeatureCollection, property: string): ExpressionSpecification | number {
  const range = rangeOf(fc, property);
  if (!range || range[0] === range[1]) return 6;
  const [lo, hi] = range;
  return ["interpolate", ["linear"], ["to-number", ["get", property], lo], lo, 4, hi, 14];
}

/** The radius sizeScale gives one value, or the plain circle's 5 px when nothing sizes the circles. */
export function radiusOf(fc: FeatureCollection, property: string | undefined, value: unknown): number {
  if (!property) return 5;
  const range = rangeOf(fc, property);
  if (!range || range[0] === range[1]) return 6;
  const v = typeof value === "number" && Number.isFinite(value) ? Math.min(Math.max(value, range[0]), range[1]) : range[0];
  return 4 + ((v - range[0]) / (range[1] - range[0])) * 10;
}

/** Whether a feature is one of the shapes that draw the map's rule, such as a spacing circle round a chosen site. */
export const isRule = (f: Feature, style: MapStyle) => !!style.rule && !!f.properties?.[style.rule];

/** Whether a feature is one the answer chose, by the style's highlight property. */
export const isChosen = (f: Feature, style: MapStyle) => !!style.highlight && !!f.properties?.[style.highlight];

/** A label's anchor: a point's own position, or the middle of a line's or shape's extent. */
export function anchorOf(f: Feature): [number, number] | null {
  if (f.geometry?.type === "Point") return f.geometry.coordinates as [number, number];
  const b = boundsOf({ type: "FeatureCollection", features: [f] });
  return b && [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];
}

/** A chosen feature farther than this many times the median distance from the middle of the chosen is left out of view. */
const OUTLIER = 3;

/**
 * What the view fits: the chosen features and the rule shapes, or every feature when nothing is chosen. With three or
 * more chosen, one far from the rest (a site on the Canary Islands in an answer on the Spanish mainland) is left out,
 * with any rule shape as far, for the caption to name.
 */
export function framed(data: MapData): FeatureCollection {
  const style = data.style ?? {};
  const chosen = data.features.filter((f) => !isRule(f, style) && isChosen(f, style));
  if (!chosen.length) return data;
  let shown = [...chosen, ...data.features.filter((f) => isRule(f, style))];
  const anchors = chosen.map(anchorOf).filter((a) => a !== null);
  if (anchors.length >= 3) {
    // a plane with a degree east shrunk to its length at the chosen's mean latitude
    const k = Math.cos((anchors.reduce((a, p) => a + p[1], 0) / anchors.length) * (Math.PI / 180));
    const mid = [anchors.reduce((a, p) => a + p[0] * k, 0) / anchors.length, anchors.reduce((a, p) => a + p[1], 0) / anchors.length];
    const far = (p: [number, number]) => Math.hypot(p[0] * k - mid[0], p[1] - mid[1]);
    const d = anchors.map(far).sort((a, b) => a - b);
    const median = d.length % 2 ? d[(d.length - 1) / 2] : (d[d.length / 2 - 1] + d[d.length / 2]) / 2;
    shown = shown.filter((f) => {
      const a = anchorOf(f);
      return !a || far(a) <= OUTLIER * median;
    });
  }
  return { type: "FeatureCollection", features: shown };
}

export type KeyItem = { label: string; token: string; mark: "dot" | "ring" | "speck" | "square" | "outline" | "line" | "thin" | "dash" };

/** Above this many points the ones not chosen draw as faint specks, since thousands of rings swamp the answer. */
export const CROWDED_POINTS = 300;

const isPoint = (f: Feature) => f.geometry?.type === "Point" || f.geometry?.type === "MultiPoint";

/** Whether a map has so many points that those not chosen draw as specks; dataPaints and mapKey agree through this. */
export const crowded = (data: MapData) => data.features.filter((f) => isPoint(f) && !isRule(f, data.style ?? {})).length > CROWDED_POINTS;
const isShape = (f: Feature) => f.geometry?.type === "Polygon" || f.geometry?.type === "MultiPolygon";

/**
 * What the drawn marks mean when the data says what the answer is: the chosen and the rest with their counts, each with
 * the mark the map draws (points when there are any, else shapes, else lines), and the rule. A count of none is left
 * out. Null for a map that marks neither, whose colours keep their own legend.
 */
export function mapKey(data: MapData): KeyItem[] | null {
  const style = data.style ?? {};
  const items: KeyItem[] = [];
  if (style.highlight) {
    const drawn = data.features.filter((f) => f.geometry && !isRule(f, style));
    const points = drawn.filter(isPoint);
    const counted = points.length ? points : drawn;
    const n = counted.filter((f) => isChosen(f, style)).length;
    // the chosen mark and the other mark, from the tokens dataPaints draws them with
    const [yes, no]: [KeyItem, KeyItem] = points.length
      ? [{ label: "", token: "signal", mark: "dot" }, { label: "", token: "text-3", mark: crowded(data) ? "speck" : "ring" }]
      : counted.some(isShape)
        ? [{ label: "", token: "signal", mark: "square" }, { label: "", token: "line", mark: "outline" }]
        : [{ label: "", token: "signal", mark: "line" }, { label: "", token: "line-strong", mark: "thin" }];
    if (n) items.push({ ...yes, label: outputCopy.chosenKey(n) });
    if (counted.length - n) items.push({ ...no, label: outputCopy.otherKey(counted.length - n) });
  }
  const rule = data.features.find((f) => isRule(f, style));
  if (rule) {
    const said = rule.properties?.[style.rule!];
    items.push({ label: typeof said === "string" ? said : outputCopy.ruleKey, token: "signal", mark: "dash" });
  }
  return items.length ? items : null;
}

/** A distance on hover: two decimals below 1 km ("0.61 km"), where the rule's margin is read, else as everywhere. */
export const hoverKm = (d: number) => (d < 1 ? `${d.toFixed(2)}\u00a0km` : km(d));

export const value = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-GB") : String(v));
export const heading = (name: string) => name.charAt(0).toUpperCase() + name.slice(1).replaceAll("_", " ");

/** The hover text of a feature: which chosen item ruled it out and how near it is, then the style's tooltip properties. */
export function hoverLines(f: Feature, style: MapStyle): string[] {
  const p = f.properties ?? {};
  const names = style.tooltip?.length ? style.tooltip : style.label ? [style.label] : [];
  const by = p.ruled_out_by;
  const d = p.distance_km;
  return [
    ...(by !== null && by !== undefined && by !== "" ? [outputCopy.ruledOut(String(by), typeof d === "number" && Number.isFinite(d) ? hoverKm(d) : undefined)] : []),
    ...names.filter((n) => p[n] !== undefined && p[n] !== null).map((n) => `${heading(n)}: ${value(p[n])}`),
  ];
}
