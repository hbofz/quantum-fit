// The world basemap under a published map: a hand-written MapLibre style over the Protomaps v4 layers of the low-zoom
// world extract, painted from the map tokens (map/basemap.ts). No labels, icons or POIs.

import type { ExpressionSpecification, StyleSpecification } from "maplibre-gl";

export const WORLD_LAYERS = ["earth", "water", "boundaries", "roads"];

const byZoom = (...stops: number[]): ExpressionSpecification => ["interpolate", ["linear"], ["zoom"], ...stops];

/** The paint of each basemap layer; `background` is the land, so a missing tile file still leaves the land colour. */
export function worldPaints(c: Record<string, string>): Record<string, Record<string, unknown>> {
  // the extract stops at zoom 7, so a street-scale answer sits on plain land rather than water and roads drawn coarse
  const fade = byZoom(11, 1, 12, 0);
  return {
    background: { "background-color": c["map-land"] },
    earth: { "fill-color": c["map-land"] },
    water: { "fill-color": c["map-water"], "fill-opacity": fade },
    boundaries: { "line-color": c["map-boundary"], "line-width": byZoom(2, 0.5, 8, 1), "line-opacity": fade },
    roads: { "line-color": c["map-road-minor"], "line-width": byZoom(5, 0.5, 12, 1.5), "line-opacity": fade },
  };
}

export function worldStyle(colors: Record<string, string>): StyleSpecification {
  const p = worldPaints(colors);
  return {
    version: 8,
    sources: { world: { type: "vector", url: "pmtiles:///tiles/world.pmtiles" } },
    layers: [
      { id: "background", type: "background", paint: p.background },
      { id: "earth", type: "fill", source: "world", "source-layer": "earth", paint: p.earth },
      {
        id: "water",
        type: "fill",
        source: "world",
        "source-layer": "water",
        filter: ["in", ["geometry-type"], ["literal", ["Polygon", "MultiPolygon"]]],
        paint: p.water,
      },
      {
        id: "boundaries",
        type: "line",
        source: "world",
        "source-layer": "boundaries",
        filter: ["==", ["get", "kind"], "country"],
        paint: p.boundaries,
      },
      {
        id: "roads",
        type: "line",
        source: "world",
        "source-layer": "roads",
        minzoom: 5,
        filter: ["all", ["in", ["get", "kind"], ["literal", ["highway", "major_road"]]], ["!=", ["get", "is_link"], true]],
        layout: { "line-join": "round", "line-cap": "round" },
        paint: p.roads,
      },
    ] as StyleSpecification["layers"],
  };
}
