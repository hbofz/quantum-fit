import { useEffect, useRef, useState } from "react";
import { PLOTLY_PALETTE } from "../../styles/color";
import { CHART_FONT, PALETTE_NAMES, SERIES, categorical, chartConfig, houseSpec, neutralRamp, paletteColor, tokenColors } from "./chartTheme";
import s from "./outputs.module.css";

type Props = { spec: any; format: string; onReady: () => void; onFail: () => void };

/** Keys that lay out several views, which cannot size themselves to the container. */
const COMPOSED = ["concat", "hconcat", "vconcat", "facet", "repeat"];

/**
 * The spec as it is embedded. Its usermeta is dropped, since vega-embed reads usermeta.embedOptions over the options
 * passed here (mode, ast, actions, a config or loader to fetch), and a published spec never sets how it is drawn. A
 * single view fills the well's width, even when it names a fixed width (Altair's default, or one wider than the
 * workspace, which would cut off labels at the right), and keeps a height of its own.
 */
export function embeddable(spec: any) {
  const { usermeta: _, ...own } = spec;
  if (COMPOSED.some((k) => k in own)) return own;
  return { height: "container", ...own, width: "container" };
}

/** The figure's template palette, lower case, which Plotly Express writes into each trace it colours. */
const templateOf = (fig: any): string[] => (fig.layout?.template?.layout?.colorway ?? []).map((v: unknown) => String(v).toLowerCase());

/** Whether a colour is the figure's own choice, not one handed out from Plotly's or the template's palette. */
const chosen = (v: unknown, template: string[]) =>
  Array.isArray(v) || (typeof v === "string" && v !== "" && !template.includes(v.toLowerCase()) && !PLOTLY_PALETTE.includes(v.toLowerCase()));

/** The traces that take the next series colour: those with no colour of their own. */
function seriesOf(fig: any): any[] {
  const template = templateOf(fig);
  return (fig.data ?? []).filter((t: any) => !chosen(t.marker?.color, template) && !chosen(t.line?.color, template));
}

/** Whether a colour is a palette name (signal, grey, quantum, classical), which always keeps its own meaning. */
const named = (v: unknown) => typeof v === "string" && v in PALETTE_NAMES;

/**
 * The traces drawn as series: every trace not coloured by a palette name or per point. More than four of them take the
 * neutral ramp whatever colours they name, so a chart never becomes a rainbow.
 */
const seriesTraces = (fig: any): any[] =>
  (fig.data ?? []).filter((t: any) => !named(t.marker?.color) && !named(t.line?.color) && !Array.isArray(t.marker?.color));

/** The figure's own layout, with its template replaced by the interface's look and its colours by the house palette. */
function plotlyLayout(fig: any, c: Record<string, string>) {
  const { template: _, ...own } = fig.layout ?? {};
  const axis = { gridcolor: c.line, linecolor: c.line, zerolinecolor: c.line, tickcolor: c.line, title: { font: { color: c["text-2"] } } };
  const series = seriesTraces(fig).length;
  return {
    ...own,
    template: {
      layout: {
        title: { font: { color: c.text, size: 15 }, x: 0, xref: "paper", xanchor: "left" },
        xaxis: { ...axis, showgrid: false },
        yaxis: { ...axis, showgrid: true, zeroline: false },
        legend: { font: { color: c["text-2"] }, orientation: "h", y: 1.02, yanchor: "bottom", x: 0 },
        hoverlabel: { bgcolor: c.bg, bordercolor: c.line, font: { color: c.text, family: CHART_FONT, size: 13 } },
      },
    },
    font: { family: CHART_FONT, size: 13, color: c["text-2"] },
    paper_bgcolor: c.bg,
    plot_bgcolor: c.bg,
    colorway:
      series > SERIES ? neutralRamp(c, series) : Array.isArray(own.colorway) ? own.colorway.map((v: unknown) => paletteColor(v, c)) : categorical(c),
    autosize: true,
  };
}

/** A trace drawn in one colour: its marker, and its line when it is a scatter trace. */
const inked = (t: any, colour: string) => ({
  ...t,
  marker: { ...t.marker, color: colour },
  ...((!t.type || String(t.type).startsWith("scatter")) && { line: { ...t.line, color: colour } }),
});

/**
 * The traces in the house palette. A trace's own colour keeps it, with a palette name taking its token's colour. The
 * traces that take series colours (none of their own, or one Plotly Express handed out from the template) take the
 * interface's categorical colours in the template's order; more than four of them take the neutral ramp, and a lone
 * trace is grey ink, as a single Vega-Lite series is.
 */
export function plotlyData(fig: any, c: Record<string, string>) {
  const template = templateOf(fig);
  const ours = categorical(c);
  const series = seriesOf(fig);
  const drawn = seriesTraces(fig);
  const ramp = drawn.length > SERIES ? neutralRamp(c, drawn.length) : null;
  const house = (v: unknown) =>
    typeof v === "string" && template.includes(v.toLowerCase()) ? ours[template.indexOf(v.toLowerCase()) % ours.length] : paletteColor(v, c);
  const swap = (v: unknown) => (Array.isArray(v) ? v.map(house) : house(v));
  return fig.data.map((t: any) => {
    if (ramp && drawn.includes(t)) return inked(t, ramp[drawn.indexOf(t)]);
    const k = series.indexOf(t);
    if (k >= 0 && fig.data.length === 1) return inked(t, c["text-2"]);
    return {
      ...t,
      ...(t.marker && { marker: { ...t.marker, color: swap(t.marker.color) } }),
      ...(t.line && { line: { ...t.line, color: swap(t.line.color) } }),
    };
  });
}

/**
 * A published chart: Vega-Lite through the expression interpreter, so no chart ever needs `unsafe-eval`, or a Plotly
 * figure through Plotly's strict build, loaded only when one is shown. Both are drawn again when the theme changes.
 */
export function Chart({ spec, format, onReady, onFail }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const [theme, setTheme] = useState(0);

  useEffect(() => {
    const watch = new MutationObserver(() => setTheme((n) => n + 1));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => watch.disconnect();
  }, []);

  useEffect(() => {
    const node = el.current!;
    const colors = tokenColors();
    let gone = false;
    let undo = () => {};
    const draw = async () => {
      if (format === "plotly") {
        // @ts-expect-error the strict bundle ships without type declarations
        const Plotly = (await import("plotly.js-strict-dist-min")).default;
        if (gone) return;
        await Plotly.newPlot(node, plotlyData(spec, colors), plotlyLayout(spec, colors), { displaylogo: false, responsive: true });
        undo = () => Plotly.purge(node);
      } else {
        const [{ default: embed }, { expressionInterpreter }] = await Promise.all([import("vega-embed"), import("vega-interpreter")]);
        if (gone) return;
        const result = await embed(node, embeddable(houseSpec(spec, colors)), {
          mode: "vega-lite",
          renderer: "svg",
          actions: false,
          ast: true,
          expr: expressionInterpreter,
          config: chartConfig(colors),
          tooltip: { theme: "custom" },
        });
        undo = () => result.finalize();
      }
      if (gone) undo();
    };
    draw().then(
      () => gone || onReady(),
      () => gone || onFail(),
    );
    return () => {
      gone = true;
      undo();
      node.replaceChildren();
    };
  }, [spec, format, theme]);

  return <div ref={el} className={s.chart} />;
}
