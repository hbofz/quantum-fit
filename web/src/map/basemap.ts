// The theme's map tokens and the basemap's credit line, shared by the published maps.

import { cssColorToRgba } from "../styles/color";

/** The wording the world extract carries in its own metadata. */
export const ATTRIBUTION = '<a href="https://www.openstreetmap.org/copyright" target="_blank">&copy; OpenStreetMap</a>';

const TOKENS = ["map-land", "map-water", "map-river", "map-road", "map-road-minor", "map-boundary", "hillshade", "hillshade-highlight", "classical", "quantum", "text", "text-2", "text-3", "bg"];

/** The map's tokens as sRGB colour strings, which every MapLibre paint value accepts. */
export function themeColors(): Record<string, string> {
  const css = getComputedStyle(document.documentElement);
  return Object.fromEntries(TOKENS.map((t) => [t, cssColorToRgba(css.getPropertyValue(`--${t}`).trim())]));
}
