// The chart look as a Vega-Lite config built from the theme's tokens, so a chart reads like the rest of the interface.

import type { FontWeight } from "vega";
import type { Config } from "vega-lite";
import { cssColorToRgba, mixRgba } from "../../styles/color";

const TOKENS = ["text", "text-2", "text-3", "line", "line-strong", "bg", "surface", "signal", "quantum", "classical", "chart-3", "chart-4"];

/** The interface face; its condensed data width and tabular figures are set on the chart container (outputs.module.css). */
export const CHART_FONT = '"Archivo Variable", system-ui, sans-serif';

/** The caption weight (type.css), which Archivo's variable axis sets though Vega's type lists only the hundreds. */
const CAPTION_WEIGHT = 450 as unknown as FontWeight;

/** The chart tokens as sRGB colour strings, read from the page like the map's (map/basemap.ts themeColors). */
export function tokenColors(): Record<string, string> {
  const css = getComputedStyle(document.documentElement);
  return Object.fromEntries(TOKENS.map((t) => [t, cssColorToRgba(css.getPropertyValue(`--${t}`).trim())]));
}

/**
 * The categorical tokens in the order a chart, a map and a legend take them: four hues that stay apart in both themes
 * (decision is the action colour, and ink in the dark theme, so it is not one of them), then the grey that also stands
 * for "other values".
 */
export const CATEGORICAL_TOKENS = ["quantum", "classical", "chart-3", "chart-4", "text-2"];

export const categorical = (c: Record<string, string>) => CATEGORICAL_TOKENS.map((t) => c[t]);

/** Axes and legends in the caption voice, a quiet rule on the value axis only, and no frame around the plot. */
export function chartConfig(c: Record<string, string>): Config {
  const label = { labelFont: CHART_FONT, labelFontSize: 13, labelFontWeight: CAPTION_WEIGHT, labelColor: c["text-2"] };
  const title = { titleFont: CHART_FONT, titleFontSize: 13, titleFontWeight: 500 as FontWeight, titleColor: c["text-2"] };
  const ramp = [c.classical, c.quantum];
  return {
    background: c.bg,
    padding: 16,
    font: CHART_FONT,
    view: { stroke: null },
    title: { font: CHART_FONT, fontSize: 15, fontWeight: 600, color: c.text, anchor: "start", offset: 12, subtitleColor: c["text-2"], subtitleFontSize: 13 },
    axis: {
      ...label,
      ...title,
      titlePadding: 8,
      labelPadding: 4,
      grid: false,
      domainColor: c.line,
      tickColor: c.line,
      tickSize: 4,
      gridColor: c.line,
    },
    // a tick about every 120 px across and 64 px up, however large the well
    axisX: { tickCount: { expr: "ceil(width / 120)" } },
    axisY: { grid: true, domain: false, ticks: false, tickCount: { expr: "ceil(height / 64)" } },
    axisBand: { grid: false, domain: true, ticks: false },
    legend: { ...label, ...title, labelFontSize: 13, symbolSize: 64, symbolStrokeWidth: 0, rowPadding: 6, padding: 0, orient: "top", direction: "horizontal", titleOrient: "left" },
    range: { category: categorical(c), ordinal: ramp, ramp, heatmap: ramp, diverging: [c.classical, c.bg, c.quantum] },
    mark: { color: c["text-2"] },
    point: { size: 64, filled: true, opacity: 1, stroke: c.bg, strokeWidth: 1 },
    circle: { size: 64, opacity: 1, stroke: c.bg, strokeWidth: 1 },
    line: { strokeWidth: 2 },
    rule: { color: c["text-2"] },
    arc: { stroke: c.bg, strokeWidth: 1 },
    text: { color: c.text, fontSize: 13, font: CHART_FONT },
  };
}

/** The colour words a published chart may use, and the tokens they stand for. */
export const PALETTE_NAMES: Record<string, string> = { signal: "signal", grey: "line-strong", quantum: "quantum", classical: "classical" };

/** At most this many series colours; a chart asking for more gets the neutral ramp. */
export const SERIES = 4;

/** `n` greys from the secondary text colour to the strong rule, for a chart with more series than colours. */
export const neutralRamp = (c: Record<string, string>, n: number) =>
  Array.from({ length: n }, (_, i) => mixRgba(c["text-2"], c["line-strong"], n > 1 ? i / (n - 1) : 0));

/** A palette name as its token's colour; anything else as it is. */
export const paletteColor = (v: unknown, c: Record<string, string>) => (typeof v === "string" && Object.hasOwn(PALETTE_NAMES, v) ? c[PALETTE_NAMES[v]] : v);

const CHANNELS = ["color", "fill", "stroke"];

/** How many colours an encoding asks for: its range's length, or its distinct values when it names categories, if more. */
function colourCount(enc: any, values: any[] | undefined) {
  const range = Array.isArray(enc.scale?.range) ? enc.scale.range.length : 0;
  const named = (enc.type === "nominal" || enc.type === "ordinal") && typeof enc.field === "string" && values;
  return Math.max(range, named ? new Set(values.map((v) => v?.[enc.field]).filter((v) => v !== undefined)).size : 0);
}

/** The rows a view reads: its inline values, the named dataset it points at (as Altair writes them), or its parent's. */
function rowsOf(view: any, datasets: Record<string, unknown> | undefined, inherited: any[] | undefined) {
  if (Array.isArray(view.data?.values)) return view.data.values;
  const named = typeof view.data?.name === "string" ? datasets?.[view.data.name] : undefined;
  return Array.isArray(named) ? named : inherited;
}

function houseView(view: any, c: Record<string, string>, datasets: Record<string, unknown> | undefined, values: any[] | undefined): any {
  const out = { ...view };
  const rows = rowsOf(view, datasets, values);
  if (view.mark && typeof view.mark === "object") {
    out.mark = { ...view.mark };
    for (const k of CHANNELS) if (k in view.mark) out.mark[k] = paletteColor(view.mark[k], c);
  }
  if (view.encoding && typeof view.encoding === "object") {
    out.encoding = { ...view.encoding };
    for (const ch of CHANNELS) {
      const e = view.encoding[ch];
      if (!e || typeof e !== "object") continue;
      const own = { ...e };
      if ("value" in e) own.value = paletteColor(e.value, c);
      const resolve = (cond: any) => (cond && typeof cond === "object" && "value" in cond ? { ...cond, value: paletteColor(cond.value, c) } : cond);
      if (e.condition) own.condition = Array.isArray(e.condition) ? e.condition.map(resolve) : resolve(e.condition);
      if (Array.isArray(e.scale?.range)) own.scale = { ...e.scale, range: e.scale.range.map((v: unknown) => paletteColor(v, c)) };
      const n = colourCount(e, rows);
      if (n > SERIES) {
        const { scheme: _, ...scale } = e.scale ?? {};
        own.scale = { ...scale, range: neutralRamp(c, n) };
      }
      out.encoding[ch] = own;
    }
  }
  if (Array.isArray(view.layer)) out.layer = view.layer.map((l: any) => houseView(l, c, datasets, rows));
  return out;
}

/**
 * A Vega-Lite spec in the house palette: a palette name where a colour goes (a mark's colour, an encoding's value,
 * condition or range) becomes its token's colour, and a colour encoding with more than four colours takes the neutral
 * ramp, counting the rows inline or in the spec's named datasets. Fields, domains, titles and data are never touched,
 * so categories named "quantum" or "signal" keep their names.
 */
export const houseSpec = (spec: any, c: Record<string, string>) => houseView(spec, c, spec.datasets, undefined);
