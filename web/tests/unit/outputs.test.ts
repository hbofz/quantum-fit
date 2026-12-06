import type { FeatureCollection } from "geojson";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { OutputVersion } from "../../src/session/types";
import { embeddable, plotlyData } from "../../src/session/outputs/Chart";
import { CATEGORICAL_TOKENS, chartConfig, houseSpec, neutralRamp } from "../../src/session/outputs/chartTheme";
import { dataPaints, type MapData } from "../../src/session/outputs/GeoMap";
import { km } from "../../src/format";
import { contrastRatio, oklchToSrgb, parseOklch } from "../../src/styles/color";
import { Document } from "../../src/session/outputs/Document";
import { boundsOf, colorScale, framed, hoverKm, hoverLines, isRule, mapKey, radiusOf, sizeScale } from "../../src/session/outputs/geo";
import { morePages, moreSheets, sheetTable } from "../../src/session/outputs/FilePreview";
import { HtmlFrame } from "../../src/session/outputs/HtmlFrame";
import { Table } from "../../src/session/outputs/Table";
import { columnFits, footerRows, formatCell, sortRows, type TableData } from "../../src/session/outputs/table";
import { tokens } from "./tokens";

const COLOURS = {
  text: "rgba(1, 1, 1, 1)",
  "text-2": "rgba(2, 2, 2, 1)",
  line: "rgba(3, 3, 3, 0.08)",
  bg: "rgba(4, 4, 4, 1)",
  quantum: "rgba(5, 5, 5, 1)",
  classical: "rgba(6, 6, 6, 1)",
  "chart-3": "rgba(7, 7, 7, 1)",
  "chart-4": "rgba(8, 8, 8, 1)",
  signal: "rgba(9, 9, 9, 1)",
  surface: "rgba(10, 10, 10, 1)",
  "text-3": "rgba(11, 11, 11, 1)",
  "line-strong": "rgba(12, 12, 12, 0.5)",
};

/** Every string anywhere in a value. */
const strings = (x: unknown): string[] =>
  typeof x === "string" ? [x] : Array.isArray(x) ? x.flatMap(strings) : x && typeof x === "object" ? Object.values(x).flatMap(strings) : [];
const looksLikeColour = (s: string) => /^(#|rgba?\(|hsla?\(|hwb\(|lab\(|lch\(|oklab\(|oklch\(|color)/i.test(s) || /^(white|black|transparent|gr[ae]y)$/i.test(s);

test("chartConfig uses only the given colours", () => {
  const config = chartConfig(COLOURS);
  const used = strings(config).filter(looksLikeColour);
  expect(used.length).toBeGreaterThan(0);
  for (const c of used) expect(Object.values(COLOURS)).toContain(c);
  // the categorical range is the five tokens, in order
  expect((config.range as { category: string[] }).category).toEqual([COLOURS.quantum, COLOURS.classical, COLOURS["chart-3"], COLOURS["chart-4"], COLOURS["text-2"]]);
});

for (const name of ["light", "dark"] as const)
  test(`the categorical colours stand apart from each other and from the text in the ${name} theme`, () => {
    const all = tokens(name);
    const t = (k: string) => all[`--${k}`];
    const hues = CATEGORICAL_TOKENS.slice(0, 4).map((k) => parseOklch(t(k)));
    for (const [i, a] of hues.entries())
      for (const b of hues.slice(i + 1)) {
        const dh = Math.abs(a[2] - b[2]) % 360;
        expect(Math.min(dh, 360 - dh)).toBeGreaterThanOrEqual(50);
      }
    // the fifth, for other values, is a grey
    expect(parseOklch(t(CATEGORICAL_TOKENS[4]))[1]).toBeLessThan(0.03);
    for (const k of CATEGORICAL_TOKENS) {
      expect(t(k), k).not.toBe(t("text"));
      for (const bg of ["bg", "map-land"]) expect(contrastRatio(oklchToSrgb(...parseOklch(t(k))), oklchToSrgb(...parseOklch(t(bg)))), `${k} on ${bg}`).toBeGreaterThanOrEqual(3);
    }
  });

test("a chart spec cannot set its own embed options", () => {
  const spec = { mark: "point", data: { values: [] }, usermeta: { embedOptions: { mode: "vega", ast: false, actions: true } } };
  const out = embeddable(spec);
  expect(out).not.toHaveProperty("usermeta");
  expect(out).toMatchObject({ mark: "point", width: "container", height: "container" });
  expect(embeddable({ hconcat: [], usermeta: {} })).toEqual({ hconcat: [] });
  // a fixed width wider than the workspace would cut off direct labels at the right; the height is the chart's own
  expect(embeddable({ mark: "line", width: 600, height: 400, padding: { right: 110 } })).toMatchObject({ width: "container", height: 400 });
});

const feature = (geometry: any, properties: Record<string, unknown> = {}) => ({ type: "Feature" as const, geometry, properties });
const fc = (...features: ReturnType<typeof feature>[]): FeatureCollection => ({ type: "FeatureCollection", features });

test("boundsOf covers points, lines and polygons, and is null when empty", () => {
  const all = fc(
    feature({ type: "Point", coordinates: [1, 2] }),
    feature({ type: "LineString", coordinates: [[-5, 0], [3, 4]] }),
    feature({ type: "Polygon", coordinates: [[[10, -3], [11, -3], [11, 9], [10, -3]]] }),
    feature({ type: "MultiPoint", coordinates: [[2, 2]] }),
  );
  expect(boundsOf(all)).toEqual([-5, -3, 11, 9]);
  expect(boundsOf(fc())).toBeNull();
  expect(boundsOf(fc(feature(null)))).toBeNull();
});

test("isRule marks the features whose rule property is set, only when the style names one", () => {
  const at = { type: "Point", coordinates: [0, 0] };
  const style = { rule: "rule" };
  expect(isRule(feature(at, { rule: true }), style)).toBe(true);
  expect(isRule(feature(at, { rule: "Half the minimum spacing" }), style)).toBe(true);
  expect(isRule(feature(at, {}), style)).toBe(false);
  expect(isRule(feature(at, { rule: false }), style)).toBe(false);
  expect(isRule(feature(at, { rule: true }), {})).toBe(false);
});

test("colorScale is categorical for few values", () => {
  const palette = ["p0", "p1", "p2", "p3", "p4"];
  const few = fc(...["Energy", "Technology", "Energy", "Utilities"].map((s) => feature({ type: "Point", coordinates: [0, 0] }, { sector: s })));
  const expr = colorScale(few, "sector", palette) as unknown[];
  expect(expr[0]).toBe("match");
  expect(expr).toEqual(["match", ["to-string", ["get", "sector"]], "Energy", "p0", "Technology", "p1", "Utilities", "p2", "p4"]);
  // many numbers ramp between two tokens
  const many = fc(...[1, 2, 3, 4, 5, 6, 7].map((n) => feature({ type: "Point", coordinates: [0, 0] }, { n })));
  const ramp = colorScale(many, "n", palette) as unknown[];
  expect(ramp[0]).toBe("interpolate");
  expect(strings(ramp).filter((s) => s.startsWith("p"))).toEqual(["p1", "p0"]);
});

test("radiusOf matches the circle sizeScale draws", () => {
  const sized: FeatureCollection = { type: "FeatureCollection", features: [10, 20, 30].map((v) => ({ type: "Feature", geometry: { type: "Point", coordinates: [0, 0] }, properties: { v } })) };
  expect([radiusOf(sized, "v", 10), radiusOf(sized, "v", 20), radiusOf(sized, "v", 30), radiusOf(sized, "v", 99)]).toEqual([4, 9, 14, 14]);
  expect(radiusOf(sized, undefined, 10)).toBe(5);
});

test("sizeScale runs from 4 px to 14 px", () => {
  const sized = fc(...[10, 30, 20].map((v) => feature({ type: "Point", coordinates: [0, 0] }, { v })));
  expect(sizeScale(sized, "v")).toEqual(["interpolate", ["linear"], ["to-number", ["get", "v"], 10], 10, 4, 30, 14]);
});

test("sortRows puts nulls last both ways", () => {
  const rows = [["b", 2], [null, 10], ["a", null], ["c", 1]];
  expect(sortRows(rows, 1, "asc").map((r) => r[1])).toEqual([1, 2, 10, null]);
  expect(sortRows(rows, 1, "desc").map((r) => r[1])).toEqual([10, 2, 1, null]);
  expect(sortRows(rows, 0, "asc").map((r) => r[0])).toEqual(["a", "b", "c", null]);
  expect(sortRows(rows, 0, "desc").map((r) => r[0])).toEqual(["c", "b", "a", null]);
  expect(rows[0]).toEqual(["b", 2]); // a copy, never in place
});

test("a chosen first column becomes the ticks, and the next column is the pinned row label", () => {
  const table: TableData = {
    columns: [{ name: "Open", type: "bool" }, { name: "Town", type: "text" }, { name: "Pallets", type: "number", format: "integer" }],
    rows: [[true, "Lyon", 4], [null, "Nice", 9]],
    total_rows: 2,
    chosen: "Open",
  };
  const html = renderToStaticMarkup(createElement(Table, { table }));
  const heads = [...html.matchAll(/<th[^>]*>(.*?)<\/th>/g)].map((m) => m[0]);
  expect(heads).toHaveLength(3);
  expect(heads[0]).toMatch(/data-pin=""/);
  expect(heads[0]).not.toMatch(/<button/);
  expect(heads[0]).toMatch(/>Open<\/span>/);
  expect(heads[1]).toMatch(/data-pin=""/);
  expect(heads[1]).toMatch(/<span>Town<\/span>/);
  expect(heads[2]).not.toMatch(/data-pin/);
  const rows = [...html.matchAll(/<tr>(.*?)<\/tr>/g)].map((m) => m[1]).slice(1);
  expect(rows[0]).toMatch(/^<td[^>]*><svg.*>Yes<\/span><\/td><td[^>]*data-pin=""[^>]*>Lyon<\/td>/);
  // a missing value reads as No, with no tick
  expect(rows[1]).toMatch(/^<td[^>]*><span[^>]*>No<\/span><\/td>/);
});

test("decimals drop trailing zeros", () => {
  const decimal = { name: "d", type: "number", format: "decimal", digits: 2 } as const;
  expect(formatCell(3.5, decimal)).toBe("3.5");
  expect(formatCell(2, decimal)).toBe("2");
  expect(formatCell(1234.567, decimal)).toBe("1,234.57");
  expect(formatCell(0.125, { name: "p", type: "number", format: "percent", digits: 1 })).toBe("12.5%");
  expect(formatCell(0.1, { name: "p", type: "number", format: "percent", digits: 1 })).toBe("10%");
});

test("formatCell joins units with a no-break space", () => {
  expect(formatCell(12.5, { name: "d", type: "number", format: "decimal", digits: 1, unit: "km" })).toBe("12.5 km");
  expect(formatCell(1234567, { name: "n", type: "number", format: "integer" })).toBe("1,234,567");
  expect(formatCell(0.1234, { name: "s", type: "number", format: "percent", digits: 1 })).toBe("12.3%");
  expect(formatCell(0.19, { name: "w", type: "number", format: "decimal", digits: 2 })).toBe("0.19");
  expect(formatCell("Exxon Mobil", { name: "c", type: "text", format: "text" })).toBe("Exxon Mobil");
  expect(formatCell(null, { name: "c", type: "number", unit: "km" })).toBe("");
});

test("short text columns stay on one line and long ones wrap from a readable width", () => {
  const columns: TableData["columns"] = [
    { name: "Stocks held", type: "text" },
    { name: "Notes", type: "text" },
    { name: "Emulator samples (of 500)", type: "number", format: "integer" },
  ];
  const rows = [
    ["AAPL, AMZN, BRK.B, JNJ, META, NVDA, TSLA, V", "x".repeat(90), 198],
    ["AMZN, BRK.B, JNJ, META, MSFT, NVDA, TSLA, V", "short", 76],
  ];
  expect(columnFits(columns, rows)).toEqual([{ nowrap: true }, { minCh: 28 }, { nowrap: true }]);
});

test("a total row is held out of sorting, given or detected", () => {
  const columns: TableData["columns"] = [{ name: "Depot", type: "text" }, { name: "Pallets", type: "number" }];
  const body = [["Lyon", 4], ["Nice", 9]];
  expect(footerRows({ columns, rows: [...body, ["Total", 13]], total_rows: 3 })).toEqual({ rows: body, footer: [["Total", 13]] });
  expect(footerRows({ columns, rows: [...body, ["Grand total", 13]], total_rows: 3 }).footer).toEqual([["Grand total", 13]]);
  expect(footerRows({ columns, rows: body, total_rows: 2, footer: [["All depots", 13]] })).toEqual({ rows: body, footer: [["All depots", 13]] });
  expect(footerRows({ columns, rows: [["Totally new", 1], ["Nice", 9]], total_rows: 2 }).footer).toEqual([]);
  expect(footerRows({ columns, rows: [["Total", 1]], total_rows: 1 }).footer).toEqual([]);
  const html = renderToStaticMarkup(createElement(Table, { table: { columns, rows: [...body, ["Total", 13]], total_rows: 3 } }));
  expect(html).toMatch(/<tfoot><tr><td class="[^"]*"[^>]*>Total<\/td><td class="num">13<\/td><\/tr><\/tfoot>/);
});

test("Document drops raw HTML", () => {
  const markdown = [
    "# Report",
    "",
    "<script>alert(1)</script>",
    "",
    '<img src="x" onerror="alert(1)">',
    "",
    "[a link](javascript:alert(1)) and [a safe one](https://example.com)",
    "",
    "| Holding | Weight |",
    "| --- | ---: |",
    "| MSFT | 0.19 |",
    "",
    "The variance is $\\sigma^2$.",
  ].join("\n");
  const html = renderToStaticMarkup(createElement(Document, { markdown }));
  expect(html).not.toMatch(/<script|alert\(1\)|onerror|<img|javascript:/i);
  expect(html).toContain('href="https://example.com"');
  expect(html).toMatch(/<div class="table-wrap"><table class="table">/);
  expect(html).toContain("<td");
  expect(html).toContain('class="katex"');
});

test("the frame sandbox allows scripts only", () => {
  const version: OutputVersion = {
    id: "a7",
    version: 1,
    format: "html",
    caption: "Which holdings move together.",
    change: "",
    url: "/api/sessions/s1/artifacts/a7",
    downloadUrl: "/api/sessions/s1/artifacts/a7?download=1",
    source: "/workspace/outputs/network.html",
    bytes: 1878,
    previews: null,
    at: 0,
  };
  const html = renderToStaticMarkup(createElement(HtmlFrame, { version, title: "Network" }));
  expect(html.match(/sandbox="[^"]*"/g)).toEqual(['sandbox="allow-scripts"']);
  expect(html).toContain('src="/api/sessions/s1/artifacts/a7/frame"');
  expect(html).toMatch(/referrerpolicy="no-referrer"/i);
  expect(html).toContain('title="Which holdings move together."');
});

test("a workbook with more sheets than its preview shows says so", () => {
  const sheet = (n: number, total?: number) => ({ name: `Sheet${n}`, columns: [], rows: [], ...(total ? { sheets_in_book: total } : {}) });
  expect(moreSheets([1, 2, 3].map((n) => sheet(n, 5)))).toBe("Showing 3 of 5 sheets. Download the workbook to see the rest.");
  expect(moreSheets([1, 2, 3].map((n) => sheet(n, 3)))).toBeUndefined();
  expect(moreSheets([1, 2, 3].map((n) => sheet(n)))).toBeUndefined();
});

/* Maps and charts that show the answer */

const fixture = (name: string): MapData => JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url), "utf8"));
const depots = fixture("depots.geojson");
const chargers = fixture("chargers.geojson");
const towns = fixture("towns.geojson");
const TOKEN_OF: Record<string, string> = COLOURS;

test("chosen items take the signal colour whatever the data names", () => {
  const circle = strings(dataPaints(COLOURS, depots)["data-circle"]);
  expect(circle).toContain(COLOURS.signal);
  for (const t of CATEGORICAL_TOKENS) expect(circle).not.toContain(TOKEN_OF[t]);
});

test("the key matches the paint", () => {
  const paints = dataPaints(COLOURS, chargers);
  expect(paints).toHaveProperty("data-rule");
  expect(paints).toHaveProperty("data-outline");
  const key = mapKey(chargers)!;
  expect(key.map((k) => k.label)).toEqual(["Chosen, 6", "Not chosen, 23", "500 m around each chosen site"]);
  expect(key.map((k) => k.mark)).toEqual(["dot", "ring", "dash"]);
  for (const k of key) expect(paintOf(paints, k.mark), k.mark).toBe(TOKEN_OF[k.token]);
  expect(mapKey(depots)!.map((k) => k.label)).toEqual(["Chosen, 7", "Not chosen, 3"]);
});

/** The colour a key mark stands for, read from the paint property that draws it: a case expression's chosen or other branch. */
function paintOf(paints: Record<string, Record<string, unknown>>, mark: string): unknown {
  const branch = (v: unknown, chosen: boolean) => (Array.isArray(v) && v[0] === "case" ? v[chosen ? 2 : 3] : v);
  const at: Record<string, [string, string, boolean]> = {
    dot: ["data-circle", "circle-color", true],
    ring: ["data-circle", "circle-stroke-color", false],
    speck: ["data-circle", "circle-color", false],
    square: ["data-outline", "line-color", true],
    outline: ["data-outline", "line-color", false],
    line: ["data-line", "line-color", true],
    thin: ["data-line", "line-color", false],
    dash: ["data-rule", "line-color", true],
  };
  const [layer, property, chosen] = at[mark];
  return branch(paints[layer][property], chosen);
}

test("a crowded map draws the points not chosen as faint specks, and the key says so", () => {
  const many: MapData = {
    ...fc(...Array.from({ length: 400 }, (_, i) => feature({ type: "Point", coordinates: [i / 100, 0] }, { chosen: i < 5 }))),
    style: { highlight: "chosen" },
  };
  const paints = dataPaints(COLOURS, many);
  const key = mapKey(many)!;
  expect(key.map((k) => k.mark)).toEqual(["dot", "speck"]);
  for (const k of key) expect(paintOf(paints, k.mark), k.mark).toBe(TOKEN_OF[k.token]);
  const circle = paints["data-circle"] as Record<string, unknown[]>;
  expect(circle["circle-radius"][3]).toBe(1.6);
  expect(circle["circle-stroke-width"][3]).toBe(0);
  // a small map keeps its rings
  expect(mapKey(chargers)!.map((k) => k.mark)).toEqual(["dot", "ring", "dash"]);
});

const shape = (x: number, chosen: boolean) => feature({ type: "Polygon", coordinates: [[[x, 0], [x + 1, 0], [x + 1, 1], [x, 0]]] }, { chosen });
const route = (x: number, chosen: boolean) => feature({ type: "LineString", coordinates: [[x, 0], [x + 1, 1]] }, { chosen });

test("a map of shapes or lines keys them with their own marks and counts", () => {
  const districts: MapData = { ...fc(shape(0, true), shape(2, true), shape(4, false)), style: { highlight: "chosen" } };
  const key = mapKey(districts)!;
  expect(key).toEqual([
    { label: "Chosen, 2", token: "signal", mark: "square" },
    { label: "Not chosen, 1", token: "line", mark: "outline" },
  ]);
  const paints = dataPaints(COLOURS, districts);
  for (const k of key) expect(paintOf(paints, k.mark), k.mark).toBe(TOKEN_OF[k.token]);
  expect(paints["data-fill"]["fill-color"]).toBe(COLOURS.signal);

  const routes: MapData = { ...fc(route(0, true), route(2, false), route(4, false)), style: { highlight: "chosen" } };
  const lines = mapKey(routes)!;
  expect(lines.map((k) => [k.label, k.mark])).toEqual([["Chosen, 1", "line"], ["Not chosen, 2", "thin"]]);
  for (const k of lines) expect(paintOf(dataPaints(COLOURS, routes), k.mark), k.mark).toBe(TOKEN_OF[k.token]);

  // a count of none is never shown
  const all: MapData = { ...fc(shape(0, true), shape(2, true)), style: { highlight: "chosen" } };
  expect(mapKey(all)!.map((k) => k.label)).toEqual(["Chosen, 2"]);
});

test("a map without highlight keeps its own colours", () => {
  expect(mapKey(towns)).toBeNull();
  expect(dataPaints(COLOURS, towns)).toEqual({
    "data-fill": { "fill-color": COLOURS["text-2"], "fill-opacity": 0.3, "fill-outline-color": COLOURS["text-2"] },
    "data-line": { "line-color": COLOURS["text-2"], "line-width": 2 },
    "data-circle": { "circle-color": COLOURS["text-2"], "circle-radius": sizeScale(towns, "weekly_pallets"), "circle-stroke-color": COLOURS.bg, "circle-stroke-width": 1.5 },
  });
});

const point = (lon: number, lat: number, properties: Record<string, unknown> = {}) => feature({ type: "Point", coordinates: [lon, lat] }, properties);
const withChosen = (data: MapData, chosen: boolean): MapData => ({
  ...data,
  features: data.features.map((f) => (f.properties?.rule ? f : { ...f, properties: { ...f.properties, chosen } })),
});

test("the view fits the chosen items, or every feature when none or all are chosen", () => {
  const all = boundsOf(chargers)!;
  const view = boundsOf(framed(chargers))!;
  const inside = ([x, y]: number[]) => x >= view[0] && x <= view[2] && y >= view[1] && y <= view[3];
  const at = (f: MapData["features"][number]) => (f.geometry as { coordinates: number[] }).coordinates;
  for (const f of chargers.features.filter((f) => f.properties?.chosen)) expect(inside(at(f))).toBe(true);
  // every rule circle lies within the view
  const circles = { type: "FeatureCollection" as const, features: chargers.features.filter((f) => f.properties?.rule) };
  const ruled = boundsOf(circles)!;
  expect(inside([ruled[0], ruled[1]]) && inside([ruled[2], ruled[3]])).toBe(true);
  // a site the answer left out, east of every circle, is outside it
  expect(chargers.features.some((f) => f.properties?.chosen === false && !inside(at(f)))).toBe(true);
  expect(view).not.toEqual(all);
  expect(boundsOf(framed(withChosen(chargers, false)))).toEqual(all);
  expect(boundsOf(framed(withChosen(chargers, true)))).toEqual(all);
});

test("a far chosen outlier is left out of the view", () => {
  const mainland = [[-3.7, 40.42], [-0.38, 39.47], [-5.98, 37.39], [-0.89, 41.65], [-2.93, 43.26], [-4.42, 36.72]];
  const data: MapData = {
    ...fc(...mainland.map(([x, y]) => point(x, y, { chosen: true })), point(-16.25, 28.47, { chosen: true }), point(-1.13, 37.99, { chosen: false }), point(-15.43, 28.1, { chosen: false })),
    style: { highlight: "chosen" },
  };
  const view = framed(data);
  expect(view.features).toHaveLength(6);
  expect(view.features.every((f) => (f.geometry as { coordinates: number[] }).coordinates[1] > 35)).toBe(true);
  expect(boundsOf(view)![1]).toBeGreaterThan(35);
});

test("hover names the chosen item that rules a site out", () => {
  const f = point(0, 0, { name: "Central Library", ruled_out_by: "The Carlyle", distance_km: 0.61 });
  expect(hoverLines(f, { tooltip: ["name"] })).toEqual(["Not chosen: 0.61 km from The Carlyle", "Name: Central Library"]);
  expect(hoverLines(point(0, 0, { ruled_out_by: "The Carlyle" }), {})).toEqual(["Not chosen, ruled out by The Carlyle"]);
  expect(hoverLines(point(0, 0, { name: "Mill City Lot" }), { label: "name" })).toEqual(["Name: Mill City Lot"]);
  expect(hoverKm(2.34)).toBe(km(2.34));
  expect(hoverKm(0.6)).toBe("0.60 km");
});

test("palette names resolve to the theme", () => {
  const spec = {
    data: { values: [{ kind: "quantum", signal: 1 }] },
    mark: { type: "bar", color: "grey" },
    encoding: {
      x: { field: "signal", type: "quantitative" },
      color: { value: "signal", field: "kind", type: "nominal", scale: { domain: ["quantum", "classical"], range: ["signal", "grey"] } },
    },
    layer: [{ mark: { type: "rule", stroke: "quantum" }, encoding: { stroke: { condition: { test: "datum.x > 1", value: "classical" }, value: "grey" } } }],
  };
  const out = houseSpec(spec, COLOURS);
  expect(out.mark.color).toBe(COLOURS["line-strong"]);
  expect(out.encoding.color.value).toBe(COLOURS.signal);
  expect(out.encoding.color.scale.range).toEqual([COLOURS.signal, COLOURS["line-strong"]]);
  expect(out.encoding.color.scale.domain).toEqual(["quantum", "classical"]);
  expect(out.encoding.x.field).toBe("signal");
  expect(out.data).toEqual(spec.data);
  expect(out.layer[0].mark.stroke).toBe(COLOURS.quantum);
  expect(out.layer[0].encoding.stroke.condition.value).toBe(COLOURS.classical);
  expect(out.layer[0].encoding.stroke.value).toBe(COLOURS["line-strong"]);
  // the spec itself is left as it was
  expect(spec.mark.color).toBe("grey");
});

const PX_COLORWAY = ["#636efa", "#EF553B", "#00cc96", "#ab63fa", "#FFA15A", "#19d3f3", "#FF6692", "#B6E880", "#FF97FF", "#FECB52"];
const pxFigure = (data: any[]) => ({ data, layout: { template: { layout: { colorway: PX_COLORWAY } } } });

test("a single Plotly trace is grey ink", () => {
  const [bar] = plotlyData({ data: [{ type: "bar", x: ["a", "b"], y: [1, 2] }], layout: {} }, COLOURS);
  expect(bar.marker.color).toBe(COLOURS["text-2"]);
  // Plotly Express writes the template's first colour into a lone trace, which is not a colour of its own
  const px = JSON.parse(readFileSync(new URL("../fixtures/sectors.plotly.json", import.meta.url), "utf8"));
  expect(px.data[0].marker.color).toBe("#636efa");
  expect(plotlyData(px, COLOURS)[0].marker.color).toBe(COLOURS["text-2"]);
  // its own colour, or a palette name, is kept or resolved
  expect(plotlyData({ data: [{ type: "bar", marker: { color: "signal" } }] }, COLOURS)[0].marker.color).toBe(COLOURS.signal);
});

test("more than four Plotly series take the neutral ramp, counting only the traces that take a series colour", () => {
  const series = (n: number) => Array.from({ length: n }, (_, i) => ({ type: "scatter", name: `s${i}`, line: { color: PX_COLORWAY[i], dash: "solid" } }));
  const six = plotlyData(pxFigure(series(6)), COLOURS);
  expect(six.map((t: any) => t.line.color)).toEqual(neutralRamp(COLOURS, 6));
  // four series and a reference line in a colour of its own keep the categorical colours
  const reference = { type: "scatter", name: "Target", line: { color: "grey", dash: "dot" } };
  const four = plotlyData(pxFigure([...series(4), reference]), COLOURS);
  expect(four.map((t: any) => t.line.color)).toEqual([COLOURS.quantum, COLOURS.classical, COLOURS["chart-3"], COLOURS["chart-4"], COLOURS["line-strong"]]);
  // fifteen traces in colours of their own (a px colour sequence such as Alphabet) still take the ramp
  const own = Array.from({ length: 15 }, (_, i) => ({ type: "bar", name: `Job ${i}`, marker: { color: `#${(i * 1118481).toString(16).padStart(6, "0")}` } }));
  expect(plotlyData(pxFigure(own), COLOURS).map((t: any) => t.marker.color)).toEqual(neutralRamp(COLOURS, 15));
});

test("more than four series take the neutral ramp", () => {
  const spec = (n: number) => ({
    data: { values: Array.from({ length: n }, (_, i) => ({ holding: `H${i}`, w: i })) },
    mark: "bar",
    encoding: { x: { field: "holding", type: "nominal" }, y: { field: "w", type: "quantitative" }, color: { field: "holding", type: "nominal", scale: { range: ["quantum", "classical"] } } },
  });
  const range = houseSpec(spec(6), COLOURS).encoding.color.scale.range;
  expect(range).toEqual(neutralRamp(COLOURS, 6));
  expect(range).toHaveLength(6);
  expect(range).not.toContain(COLOURS.quantum);
  expect(range[0]).toBe(COLOURS["text-2"]);
  expect(range[5]).toBe(COLOURS["line-strong"]);
  // a range of five names is more than four colours too
  expect(houseSpec({ mark: "bar", encoding: { color: { field: "k", type: "nominal", scale: { range: ["a", "b", "c", "d", "e"] } } } }, COLOURS).encoding.color.scale.range).toHaveLength(5);
  const four = { ...spec(4), encoding: { ...spec(4).encoding, color: { field: "holding", type: "nominal" } } };
  expect(houseSpec(four, COLOURS)).toEqual(four);
});

test("an Altair chart's named datasets count towards the ramp", () => {
  // the shape Altair 6.3's to_json() writes: the rows in top-level datasets, the view pointing at them by name
  const altair = {
    $schema: "https://vega.github.io/schema/vega-lite/v6.4.1.json",
    config: { view: { continuousHeight: 300, continuousWidth: 300 } },
    data: { name: "data-d6387ae399ed037e4d4b90214da212c1" },
    datasets: { "data-d6387ae399ed037e4d4b90214da212c1": ["Technology", "Energy", "Health care", "Financials", "Utilities", "Consumer staples"].map((sector, i) => ({ sector, weight: 0.24 - i * 0.02 })) },
    encoding: { color: { field: "sector", legend: null, type: "nominal" }, x: { field: "sector", type: "nominal" }, y: { field: "weight", type: "quantitative" } },
    mark: { type: "bar" },
  };
  expect(houseSpec(altair, COLOURS).encoding.color.scale.range).toEqual(neutralRamp(COLOURS, 6));
  // a layered chart from the workspace image: each layer names its own dataset, and the rule's colour is a palette name
  const layered = JSON.parse(readFileSync(new URL("../fixtures/sectors.vl.json", import.meta.url), "utf8"));
  const out = houseSpec(layered, COLOURS);
  expect(out.layer[0].encoding.color.scale.range).toEqual(neutralRamp(COLOURS, 6));
  expect(out.layer[1].mark.color).toBe(COLOURS.signal);
  expect(out.datasets).toEqual(layered.datasets);
});

test("a single series is grey ink", () => {
  expect((chartConfig(COLOURS).mark as { color: string }).color).toBe(COLOURS["text-2"]);
});

test("the key column is drawn straight after the row label, wherever it sits in the data", () => {
  const table: TableData = {
    columns: [
      { name: "Product", type: "text", format: "text" },
      { name: "Category", type: "text", format: "text" },
      { name: "Sales ($)", type: "number", format: "integer" },
      { name: "Loss ($)", type: "number", format: "integer" },
    ],
    rows: [["Barricks table", "Furniture", 2171, 2750]],
    total_rows: 1,
    key: "Loss ($)",
  };
  const html = renderToStaticMarkup(createElement(Table, { table }));
  const heads = [...html.matchAll(/<th[^>]*>.*?<span>([^<]+)<\/span>/g)].map((m) => m[1]);
  expect(heads).toEqual(["Product", "Loss ($)", "Category", "Sales ($)"]);
  const cells = [...html.matchAll(/<td[^>]*>([^<]*)<\/td>/g)].map((m) => m[1]);
  expect(cells).toEqual(["Barricks table", "2,750", "Furniture", "2,171"]);
});

test("sheetTable reads a column of numbers written as text as a number column and keeps the text", () => {
  const table = sheetTable({ name: "towns", columns: ["town", "lat"], rows: [["Derby", "52.48"], ["Leek", "-1.9"], ["Ely", ""]] });
  expect(table.columns.map((c) => c.type)).toEqual(["text", "number"]);
  expect(table.rows.map((r) => r[1])).toEqual(["52.48", "-1.9", ""]);
  expect(formatCell("52.48142", table.columns[1])).toBe("52.48142");
});

test("sheetTable takes the row total from the sheet when it has one", () => {
  expect(sheetTable({ name: "n", columns: ["n"], rows: [["1"]], total_rows: 500 }).total_rows).toBe(500);
  expect(sheetTable({ name: "n", columns: ["n"], rows: [["1"]] }).total_rows).toBe(1);
});

test("sortRows orders numbers written as text by value", () => {
  const rows = [["10"], ["-2"], ["9"], ["-10"]];
  expect(sortRows(rows, 0, "asc").map((r) => r[0])).toEqual(["-10", "-2", "9", "10"]);
});

test("morePages says when only the first pages are shown", () => {
  expect(morePages(6, 30)).toBe("The first 6 of 30 pages are shown. Download the file for the rest.");
  expect(morePages(6, 6)).toBeUndefined();
  expect(morePages(3, undefined)).toBeUndefined();
});
