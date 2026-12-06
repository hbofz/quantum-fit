import type { FeatureCollection } from "geojson";
import * as maplibregl from "maplibre-gl";
import type { ErrorEvent, ExpressionSpecification, Map as MapLibre, MapMouseEvent } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { type CSSProperties, useEffect, useRef, useState } from "react";
import * as copy from "../../copy";
import { ATTRIBUTION, themeColors } from "../../map/basemap";
import { canDraw, registerProtocol } from "../../map/protocol";
import { CATEGORICAL_TOKENS, categorical, tokenColors } from "./chartTheme";
import { anchorOf, boundsOf, categoriesOf, colorScale, crowded, framed, heading, hoverLines, isCategorical, isChosen, isRule, type KeyItem, mapKey, radiusOf, rangeOf, sizeScale, value } from "./geo";
import s from "./outputs.module.css";
import { WORLD_LAYERS, worldPaints, worldStyle } from "./worldStyle";

export type MapStyle = { color_by?: string; size_by?: string; label?: string; highlight?: string; rule?: string; tooltip?: string[] };
export type MapData = FeatureCollection & { style?: MapStyle };

type Props = { data: MapData; title: string; onReady: () => void };

const PADDING = 48;
const MAX_ZOOM = 17;
const MAX_LABELS = 40;
const DATA_LAYERS = ["data-fill", "data-line", "data-circle"];

const colors = () => ({ ...themeColors(), ...tokenColors() });

/** A chosen item's circle radius when nothing sizes the circles. */
const CHOSEN_RADIUS = 7;

/**
 * The paint of each data layer. When the data marks what the answer chose, the colours follow that alone, whatever
 * color_by names: chosen items solid signal with a surface halo, the rest small hollow grey rings, thin grey lines and
 * unfilled shapes. The rule shapes are signal dashes either way.
 */
export function dataPaints(c: Record<string, string>, data: MapData): Record<string, Record<string, unknown>> {
  const style = data.style ?? {};
  const rule: Record<string, Record<string, unknown>> = style.rule ? { "data-rule": { "line-color": c.signal, "line-opacity": 0.75, "line-dasharray": [2, 2], "line-width": 1.5 } } : {};
  if (style.highlight) {
    const chosen: ExpressionSpecification = ["to-boolean", ["get", style.highlight]];
    const pick = (yes: any, no: any): ExpressionSpecification => ["case", chosen, yes, no];
    const specks = crowded(data);
    return {
      "data-fill": { "fill-color": c.signal, "fill-opacity": pick(0.12, 0) },
      "data-outline": { "line-color": pick(c.signal, c.line), "line-width": pick(2, 1) },
      "data-line": { "line-color": pick(c.signal, c["line-strong"]), "line-width": pick(3, 1.5) },
      "data-circle": {
        "circle-color": pick(c.signal, c["text-3"]),
        "circle-opacity": pick(1, specks ? 0.5 : 0),
        "circle-radius": pick(style.size_by ? sizeScale(data, style.size_by) : CHOSEN_RADIUS, specks ? 1.6 : 3.5),
        "circle-stroke-color": pick(c.surface, c["text-3"]),
        "circle-stroke-width": pick(2, specks ? 0 : 1.5),
      },
      ...rule,
    };
  }
  const color: ExpressionSpecification | string = style.color_by ? colorScale(data, style.color_by, categorical(c)) : c["text-2"];
  return {
    "data-fill": { "fill-color": color, "fill-opacity": 0.3, "fill-outline-color": color },
    "data-line": { "line-color": color, "line-width": 2 },
    "data-circle": {
      "circle-color": color,
      "circle-radius": style.size_by ? sizeScale(data, style.size_by) : 5,
      "circle-stroke-color": c.bg,
      "circle-stroke-width": 1.5,
    },
    ...rule,
  };
}

function paint(m: MapLibre, data: MapData) {
  const c = colors();
  for (const [layer, props] of Object.entries({ ...worldPaints(c), ...dataPaints(c, data) }))
    if (m.getLayer(layer)) for (const [name, v] of Object.entries(props)) m.setPaintProperty(layer, name as never, v as never);
}

/** The sides a name may sit on around its feature, in the order they are tried. */
const PLACES = ["right", "left", "above", "below"] as const;

type Label = { el: HTMLElement; highlighted: boolean };

type Box = { left: number; right: number; top: number; bottom: number; chosen?: boolean };

/**
 * Each name takes the first side of its feature where it neither overlaps a name placed before it, nor covers a drawn
 * point in `dots`, nor runs out of the well. A highlighted name that finds no such side takes the first side clear of
 * the other names and chosen points, letting it cover grey rings, so no chosen point ever sits under a name. A name
 * that still has no side is hidden, since overlapping names read worse than a missing one; hover still names it.
 */
function declutter(labels: Label[], well: HTMLElement, dots: Box[] = []) {
  const box = well.getBoundingClientRect();
  const placed: Box[] = [];
  const inside = (r: DOMRect) => r.left >= box.left && r.right <= box.right && r.top >= box.top && r.bottom <= box.bottom;
  const meets = (r: Box, p: Box, margin: number) => r.left < p.right + margin && r.right > p.left - margin && r.top < p.bottom && r.bottom > p.top;
  const clear = (r: DOMRect, all = true) => !placed.some((p) => meets(r, p, 4)) && !dots.some((d) => (all || d.chosen) && meets(r, d, 0));
  for (const { el, highlighted } of labels) {
    delete el.dataset.hidden;
    let free: (typeof PLACES)[number] | undefined;
    let fair: (typeof PLACES)[number] | undefined;
    for (const place of PLACES) {
      el.dataset.place = place;
      const r = el.getBoundingClientRect();
      if (inside(r) && clear(r)) {
        free = place;
        break;
      }
      fair ??= inside(r) && clear(r, false) ? place : undefined;
    }
    // a highlighted name may cover grey rings, never another name or a chosen point
    const place = free ?? (highlighted ? fair : undefined);
    if (place) {
      el.dataset.place = place;
      placed.push(el.getBoundingClientRect());
    } else el.dataset.hidden = "";
  }
}

/**
 * A published GeoJSON map on the world basemap: its features as circles, lines and shapes, coloured and sized by the
 * properties its style names, or chosen against the rest when it marks what the answer chose, with its rule drawn as
 * dashes, framed to fit the answer, with up to 40 names and the tooltip properties on hover.
 */
export function GeoMap({ data, title, onReady }: Props) {
  const well = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState<"map" | "plain" | "none">(() => (canDraw() ? "map" : "none"));
  const [ready, setReady] = useState(false);
  const style = data.style ?? {};

  useEffect(() => {
    if (mode === "none") return setReady(true);
    registerProtocol();
    const bounds = boundsOf(framed(data));
    let m: MapLibre;
    try {
      m = new maplibregl.Map({
        container: well.current!,
        style: worldStyle(colors()),
        ...(bounds ? { bounds, fitBoundsOptions: { padding: PADDING, maxZoom: MAX_ZOOM } } : { center: [0, 20] as [number, number], zoom: 1 }),
        maxZoom: MAX_ZOOM,
        // the world extract carries OpenStreetMap data only
        attributionControl: { compact: true, customAttribution: ATTRIBUTION },
        dragRotate: false,
        pitchWithRotate: false,
        touchPitch: false,
        fadeDuration: 0,
        canvasContextAttributes: { preserveDrawingBuffer: navigator.webdriver },
        cooperativeGestures: matchMedia("(pointer: coarse)").matches,
      });
    } catch {
      return setMode("none");
    }
    m.touchZoomRotate.disableRotation();
    m.getCanvasContainer().setAttribute("role", "img");
    m.getCanvasContainer().setAttribute("aria-label", copy.outputCopy.mapLabel(title));
    m.getCanvas().removeAttribute("role");
    m.getCanvas().removeAttribute("aria-label");

    const labels: Label[] = [];
    // a chosen point's radius as dataPaints draws it
    const chosenRadius = (f: MapData["features"][number]) => (style.size_by ? radiusOf(data, style.size_by, f.properties?.[style.size_by]) : CHOSEN_RADIUS);
    m.on("style.load", () => {
      m.addSource("data", { type: "geojson", data });
      const p = dataPaints(colors(), data);
      const ruled: ExpressionSpecification = ["to-boolean", ["get", style.rule ?? ""]];
      // the data layers leave the rule shapes to their own dashed layer
      const is = (...types: string[]): ExpressionSpecification => [
        "all",
        ["in", ["geometry-type"], ["literal", types]],
        ...(style.rule ? [["!", ruled] as ExpressionSpecification] : []),
      ];
      const round = { "line-join": "round", "line-cap": "round" } as const;
      m.addLayer({ id: "data-fill", type: "fill", source: "data", filter: is("Polygon", "MultiPolygon"), paint: p["data-fill"] });
      if (style.highlight) m.addLayer({ id: "data-outline", type: "line", source: "data", filter: is("Polygon", "MultiPolygon"), paint: p["data-outline"], layout: round });
      if (style.rule) m.addLayer({ id: "data-rule", type: "line", source: "data", filter: ruled, paint: p["data-rule"] });
      m.addLayer({ id: "data-line", type: "line", source: "data", filter: is("LineString", "MultiLineString"), paint: p["data-line"], layout: round });
      m.addLayer({ id: "data-circle", type: "circle", source: "data", filter: is("Point", "MultiPoint"), paint: p["data-circle"] });
      if (style.label) {
        const size = (f: MapData["features"][number]) => Number(style.size_by ? f.properties?.[style.size_by] : 0) || 0;
        const lit = (f: MapData["features"][number]) => isChosen(f, style);
        // with an answer marked, only the chosen are named; highlighted features first, then points before lines and
        // shapes, then the largest first
        const named = data.features
          .filter((f) => (!style.highlight || lit(f)) && !isRule(f, style))
          .filter((f) => f.properties?.[style.label!] !== null && f.properties?.[style.label!] !== undefined && anchorOf(f))
          .map((f, i) => ({ f, i }))
          .sort((a, b) => Number(lit(b.f)) - Number(lit(a.f)) || Number(b.f.geometry?.type === "Point") - Number(a.f.geometry?.type === "Point") || size(b.f) - size(a.f) || a.i - b.i)
          .slice(0, MAX_LABELS);
        for (const { f } of named) {
          const at = document.createElement("div");
          at.className = s.labelAt;
          const el = document.createElement("div");
          el.className = s.label;
          el.textContent = String(f.properties![style.label]);
          const point = f.geometry?.type === "Point";
          // clear of the circle: its radius and a few pixels
          el.style.setProperty("--gap", `${point ? (style.highlight ? chosenRadius(f) : radiusOf(data, style.size_by, f.properties?.[style.size_by ?? ""])) + 4 : 4}px`);
          if (lit(f)) el.dataset.highlight = "";
          at.append(el);
          labels.push({ el, highlighted: lit(f) });
          new maplibregl.Marker({ element: at, anchor: "center" }).setLngLat(anchorOf(f)!).addTo(m);
        }
      }
    });
    // with an answer marked, a name keeps off every drawn point where it can, so no grey ring hides under a name
    const specksDrawn = crowded(data);
    const points = style.highlight
      ? data.features.flatMap((f) =>
          f.geometry?.type === "Point" && !isRule(f, style) ? [{ at: f.geometry.coordinates as [number, number], r: isChosen(f, style) ? chosenRadius(f) : specksDrawn ? 1.6 : 3.5, chosen: isChosen(f, style) }] : [],
        )
      : [];
    const tidy = () => {
      // a move can end after the map has left the page
      if (!well.current) return;
      const box = well.current.getBoundingClientRect();
      const dots = points.map(({ at, r, chosen }) => {
        const { x, y } = m.project(at);
        return { left: box.left + x - r, right: box.left + x + r, top: box.top + y - r, bottom: box.top + y + r, chosen };
      });
      declutter(labels, well.current, dots);
    };
    m.on("moveend", tidy);
    m.once("idle", () => {
      tidy();
      setReady(true);
    });
    m.on("error", (e: ErrorEvent & { sourceId?: string }) => {
      if (!(e.sourceId === "world" || /\/tiles\//.test(e.error?.message ?? "")) || !m.getStyle()) return;
      for (const id of WORLD_LAYERS) if (m.getLayer(id)) m.removeLayer(id);
      if (m.getSource("world")) m.removeSource("world");
      setMode("plain");
    });
    m.on("webglcontextlost", () => setMode("none"));

    // the tooltip properties of the feature under the pointer, as plain text
    const popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, className: s.tip, offset: 10, maxWidth: "280px" });
    const hover = (e: MapMouseEvent) => {
      const layers = DATA_LAYERS.filter((l) => m.getLayer(l));
      const f = m.queryRenderedFeatures([[e.point.x - 4, e.point.y - 4], [e.point.x + 4, e.point.y + 4]], { layers })[0];
      const lines = f ? hoverLines(f, style) : [];
      m.getCanvas().style.cursor = lines.length ? "pointer" : "";
      if (lines.length) popup.setLngLat(e.lngLat).setText(lines.join("\n")).addTo(m);
      else popup.remove();
    };
    m.on("mousemove", hover);
    m.on("click", hover);
    m.getCanvas().addEventListener("mouseleave", () => popup.remove());

    const sized = new ResizeObserver(() => m.resize());
    sized.observe(well.current!);
    const watch = new MutationObserver(() => paint(m, data));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => {
      watch.disconnect();
      sized.disconnect();
      popup.remove();
      m.remove();
    };
  }, [mode === "none"]);

  useEffect(() => void (ready && onReady()), [ready]);

  // what is chosen is the answer, so a map that marks it drops the color_by colours and their legend
  const own = style.color_by && !style.highlight ? <Legend data={data} property={style.color_by} /> : null;
  const key = mapKey(data);
  const legend = own || key ? <>{own}{key ? <Key items={key} /> : null}</> : null;
  return (
    <div className={s.map}>
      <div className={s.well} data-map="" data-map-ready={ready ? "true" : undefined}>
        {mode === "none" ? null : <div ref={well} className={s.canvas} />}
      </div>
      {mode !== "map" || legend ? (
        <div className={`${s.foot} t-caption`}>
          {mode !== "map" ? <p className="t-small">{mode === "plain" ? copy.outputCopy.noTiles : copy.outputCopy.noWebgl}</p> : null}
          {legend}
        </div>
      ) : null}
    </div>
  );
}

const swatch = (token: string) => <span className={s.swatch} style={{ background: `var(--${token})` }} aria-hidden="true" />;

/** The marks of an answer's map, each drawn as the map draws it, from the same token. */
function Key({ items }: { items: KeyItem[] }) {
  return (
    <ul className={s.legend}>
      {items.map((k) => (
        <li key={k.label}>
          <span className={s.mark} data-mark={k.mark} style={{ "--mark": `var(--${k.token})` } as CSSProperties} aria-hidden="true" />
          {k.label}
        </li>
      ))}
    </ul>
  );
}

/** What the colours mean: one swatch per category, or the ramp's two ends with their figures. */
function Legend({ data, property }: { data: MapData; property: string }) {
  const range = rangeOf(data, property);
  if (!isCategorical(data, property) && range)
    return (
      <ul className={s.legend}>
        <li className={s.key}>{heading(property)}</li>
        <li className={`${s.ramp} num`}>
          {swatch(CATEGORICAL_TOKENS[1])}
          {value(range[0])}
        </li>
        <li className={`${s.ramp} num`}>
          {swatch(CATEGORICAL_TOKENS[0])}
          {value(range[1])}
        </li>
      </ul>
    );
  const values = categoriesOf(data, property);
  const own = values.length <= 5 ? values : values.slice(0, 4);
  return (
    <ul className={s.legend}>
      <li className={s.key}>{heading(property)}</li>
      {own.map((v, i) => (
        <li key={v}>
          {swatch(CATEGORICAL_TOKENS[i])}
          {v}
        </li>
      ))}
      {own.length < values.length ? (
        <li>
          {swatch(CATEGORICAL_TOKENS[4])}
          {copy.outputCopy.otherValues}
        </li>
      ) : null}
    </ul>
  );
}
