// Colour conversion for checks and canvas paint values. CSS colour literals are allowed here and in tokens.css only.

export type Rgba = [number, number, number, number];

const gamma = (x: number) => (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055);
const linear = (x: number) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
const clip = (x: number) => Math.min(1, Math.max(0, x));

/** OKLCH to gamma-encoded sRGB channels in 0..1, clipped to the sRGB gamut. */
export function oklchToSrgb(l: number, c: number, h: number, alpha = 1): Rgba {
  const a = c * Math.cos((h * Math.PI) / 180);
  const b = c * Math.sin((h * Math.PI) / 180);
  const l_ = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m_ = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s_ = (l - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const rgb = [
    4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
    -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
    -0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_,
  ].map((x) => gamma(clip(x)));
  return [rgb[0], rgb[1], rgb[2], alpha];
}

/** "oklch(L C H)" or "oklch(L C H / A)" to [L, C, H, A]; L and A may be percentages. */
export function parseOklch(css: string): [number, number, number, number] {
  const m = css.trim().match(/^oklch\(\s*([\d.]+%?)\s+([\d.]+)\s+([\d.]+)(?:deg)?\s*(?:\/\s*([\d.]+%?))?\s*\)$/);
  if (!m) throw new Error(`not an oklch() colour: ${css}`);
  const num = (s: string) => (s.endsWith("%") ? parseFloat(s) / 100 : parseFloat(s));
  return [num(m[1]), parseFloat(m[2]), parseFloat(m[3]), m[4] === undefined ? 1 : num(m[4])];
}

const luminance = ([r, g, b]: Rgba) => 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);

/** WCAG 2 contrast ratio; a translucent foreground is composited over the (opaque) background first. */
export function contrastRatio(fg: Rgba, bg: Rgba): number {
  const a = fg[3];
  const over: Rgba = [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a)) as Rgba;
  const [hi, lo] = [luminance(over), luminance(bg)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

let ctx: CanvasRenderingContext2D | null = null;

/** Any CSS colour the browser understands as "rgba(r, g, b, a)", for paint values that only accept sRGB. */
export function cssColorToRgba(value: string): string {
  ctx ??= Object.assign(document.createElement("canvas"), { width: 1, height: 1 }).getContext("2d", {
    willReadFrequently: true,
  })!;
  ctx.clearRect(0, 0, 1, 1);
  ctx.fillStyle = "rgba(0, 0, 0, 0)";
  ctx.fillStyle = value;
  ctx.fillRect(0, 0, 1, 1);
  const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
  return `rgba(${r}, ${g}, ${b}, ${Math.round((a / 255) * 1000) / 1000})`;
}

/** The colour a share `t` of the way from one "rgba(r, g, b, a)" string to another, mixed in sRGB. */
export function mixRgba(from: string, to: string, t: number): string {
  const parts = (s: string) => (s.match(/[\d.]+/g) ?? []).map(Number);
  const [a, b] = [parts(from), parts(to)];
  const [r, g, bl] = [0, 1, 2].map((i) => Math.round(a[i] + (b[i] - a[i]) * t));
  return `rgba(${r}, ${g}, ${bl}, ${Math.round((a[3] + (b[3] - a[3]) * t) * 1000) / 1000})`;
}

/**
 * The colours Plotly hands out from a palette rather than a figure choosing them: plotly.js's own colorway and the
 * "plotly" template's, which Plotly Express writes into every trace. Lower case.
 */
export const PLOTLY_PALETTE = [
  ...["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"],
  ...["#636efa", "#ef553b", "#00cc96", "#ab63fa", "#ffa15a", "#19d3f3", "#ff6692", "#b6e880", "#ff97ff", "#fecb52"],
];
