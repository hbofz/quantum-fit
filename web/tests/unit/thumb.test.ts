import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import type { MapData } from "../../src/session/outputs/GeoMap";
import type { TableData } from "../../src/session/outputs/table";
import { chartThumb, mapThumb, tableThumb, THUMB } from "../../src/session/thumb";

const fixture = (name: string) => JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url), "utf8"));

test("mapThumb fits the points in the box and marks the chosen", () => {
  const data: MapData = fixture("depots.geojson");
  const points = mapThumb(data)!;
  expect(points).toHaveLength(data.features.length);
  for (const p of points) {
    expect(p.x).toBeGreaterThanOrEqual(THUMB.pad);
    expect(p.x).toBeLessThanOrEqual(THUMB.w - THUMB.pad);
    expect(p.y).toBeGreaterThanOrEqual(THUMB.pad);
    expect(p.y).toBeLessThanOrEqual(THUMB.h - THUMB.pad);
  }
  expect(points.filter((p) => p.chosen)).toHaveLength(data.features.filter((f) => f.properties?.held === true).length);
  // the northernmost point sits higher than the southernmost
  const lat = data.features.map((f) => (f.geometry as { coordinates: number[] }).coordinates[1]);
  expect(points[lat.indexOf(Math.max(...lat))].y).toBeLessThan(points[lat.indexOf(Math.min(...lat))].y);

  const one: MapData = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [-1.9, 52.5] } }] };
  expect(mapThumb(one)).toEqual([{ x: 32, y: 24, chosen: false }]);
  // points along one parallel spread across the width
  const row: MapData = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "MultiPoint", coordinates: [[0, 10], [5, 10]] } }] };
  expect(mapThumb(row)).toEqual([{ x: 4, y: 24, chosen: false }, { x: 60, y: 24, chosen: false }]);

  // x is shrunk by the cosine of the mean latitude, so a degree east is shorter than a degree north at 60 N
  const north: MapData = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "MultiPoint", coordinates: [[0, 60], [1, 61]] } }] };
  const [a, b] = mapThumb(north)!;
  expect(Math.abs(b.x - a.x) / Math.abs(b.y - a.y)).toBeCloseTo(Math.cos((60.5 * Math.PI) / 180), 5);
  // at most 400 points are drawn
  const many: MapData = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "MultiPoint", coordinates: Array.from({ length: 401 }, (_, i) => [i / 100, 50]) } }] };
  expect(mapThumb(many)).toHaveLength(400);

  const lines: MapData = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[0, 0], [1, 1]] } }] };
  expect(mapThumb(lines)).toBeNull();
  // the shapes that draw a rule are not sites
  const rule: MapData = { ...one, style: { rule: "spacing" }, features: [{ ...one.features[0], properties: { spacing: true } }] };
  expect(mapThumb(rule)).toBeNull();
});

test("tableThumb ticks the chosen rows", () => {
  const decision: TableData = fixture("depot-decision.table.json");
  const open = decision.columns.findIndex((c) => c.name === "Open");
  expect(tableThumb(decision)).toEqual(decision.rows.slice(0, 5).map((r) => r[open] === true));
  expect(tableThumb(fixture("holdings.table.json"))).toEqual([false, false, false, false, false]);
  // a short table draws only the rows it has
  expect(tableThumb({ ...decision, rows: decision.rows.slice(0, 2), total_rows: 2 })).toEqual([true, true]);
});

test("chartThumb draws a Vega-Lite or Plotly chart's values as bars", () => {
  const spec = { mark: "bar", data: { values: [{ v: -4 }, { v: 0 }, { v: 6 }] }, encoding: { y: { field: "v", type: "quantitative" } } };
  expect(chartThumb(spec)).toEqual({ kind: "bars", values: [0, 0.4, 1] });
  expect(chartThumb({ layer: [spec] })).toEqual({ kind: "bars", values: [0, 0.4, 1] });
  // a nominal y falls back to the quantitative x
  const across = { mark: "bar", data: { values: [{ n: "a", v: 2 }, { n: "b", v: 4 }] }, encoding: { y: { field: "n", type: "nominal" }, x: { field: "v", type: "quantitative" } } };
  expect(chartThumb(across)).toEqual({ kind: "bars", values: [0, 1] });
  const long = { ...spec, data: { values: Array.from({ length: 20 }, (_, i) => ({ v: i })) } };
  expect((chartThumb(long) as { values: number[] }).values).toHaveLength(12);
  expect(chartThumb({ data: [{ y: [3, 3] }] })).toEqual({ kind: "bars", values: [1, 1] });
  expect(chartThumb({ mark: "bar" })).toBeNull();
});

test("chartThumb draws a scatter as points", () => {
  const scatter = { mark: { type: "point" }, data: { values: [{ a: 0, b: 10 }, { a: 5, b: 20 }, { a: 10, b: 15 }] }, encoding: { x: { field: "a", type: "quantitative" }, y: { field: "b", type: "quantitative" } } };
  expect(chartThumb(scatter)).toEqual({ kind: "points", points: [{ x: 0, y: 0 }, { x: 0.5, y: 1 }, { x: 1, y: 0.5 }] });
  expect(chartThumb({ ...scatter, mark: "circle" })?.kind).toBe("points");
  // a layered spec whose mark is on the layer and whose channels sit on the view around it
  const risk = chartThumb(fixture("chart-v2.vl.json"));
  expect(risk?.kind).toBe("points");
  expect((risk as { points: { x: number; y: number }[] }).points).toHaveLength(10);
  for (const p of (chartThumb(fixture("chart-v1.vl.json")) as { points: { x: number; y: number }[] }).points)
    for (const v of [p.x, p.y]) expect(v >= 0 && v <= 1).toBe(true);
  // Plotly markers, with a flat axis in the middle; lines stay bars
  expect(chartThumb({ data: [{ mode: "markers", x: [1, 3], y: [2, 2] }] })).toEqual({ kind: "points", points: [{ x: 0, y: 0.5 }, { x: 1, y: 0.5 }] });
  expect(chartThumb({ data: [{ mode: "lines", x: [1, 3], y: [2, 4] }] })).toEqual({ kind: "bars", values: [0, 1] });
});

test("chartThumb reads an Altair spec's named dataset and draws a line chart as its points", () => {
  const spec = {
    datasets: { "data-1": [{ year: 2010, share: 8 }, { year: 2015, share: 20 }, { year: 2020, share: 45 }] },
    layer: [{ data: { name: "data-1" }, mark: { type: "line" }, encoding: { x: { field: "year", type: "quantitative" }, y: { field: "share", type: "quantitative" } } }],
  };
  const thumb = chartThumb(spec);
  expect(thumb?.kind).toBe("points");
  expect(thumb?.kind === "points" && thumb.points.map((p) => p.y)).toEqual([0, 12 / 37, 1]);
});
