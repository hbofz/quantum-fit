// Number, time and money formatting for every surface: en-GB, with a no-break space before a unit.

const UNIT = "\u00a0";
const pad = (n: number) => String(n).padStart(2, "0");

const WHOLE = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const tenth = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const percent = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 1 });
const dollars = new Intl.NumberFormat("en-GB", { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });
const hourMinute = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** "25 km", with one decimal below 10 km ("0.4 km"). */
export const km = (n: number) => `${Math.round(n * 10) / 10 < 10 ? tenth.format(n) : WHOLE.format(n)}${UNIT}km`;

/** A share from 0 to 1: "97.2%", "100%". Only a whole share reads as 100%. */
export const pct = (x: number) => percent.format(x < 1 ? Math.min(x, 0.999) : x);

/** Minutes from midnight on a 24-hour clock: "13:05". */
export function clock(min: number) {
  const m = Math.round(min);
  return `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
}

/** A length of time in words: "48 s", "1 min 48 s", "1 h 02 min". */
export function duration(s: number) {
  const t = Math.round(s);
  if (t < 60) return `${t}${UNIT}s`;
  if (t < 3600) return `${Math.floor(t / 60)}${UNIT}min ${pad(t % 60)}${UNIT}s`;
  return `${Math.floor(t / 3600)}${UNIT}h ${pad(Math.floor(t / 60) % 60)}${UNIT}min`;
}

/** A running timer: "01:48", "1:02:05". */
export function elapsed(s: number) {
  const t = Math.floor(s);
  const mmss = `${pad(Math.floor(t / 60) % 60)}:${pad(t % 60)}`;
  return t < 3600 ? mmss : `${Math.floor(t / 3600)}:${mmss}`;
}

/** "$0.84" */
export const usd = (x: number) => dollars.format(x);

/** A whole number with thousands separators: "5,831". */
export const whole = (n: number) => WHOLE.format(n);

/** A measured value with grouping and at most `digits` decimals, and a true minus sign: "4,200", "6.4", "\u2212125.66". */
export const figure = (n: number, digits = 2) =>
  new Intl.NumberFormat("en-GB", { maximumFractionDigits: digits }).format(n).replace("-", "\u2212");

/** "1 hub", "12 hubs" */
export const count = (n: number, one: string, many: string) => `${WHOLE.format(n)} ${n === 1 ? one : many}`;

/** An event time (epoch seconds) as a date in the viewer's time zone: "12 Nov 2026". */
export const date = (at: number) => day.format(at * 1000);

/** An event time (epoch seconds) as a time of day in the viewer's time zone: "14:02". */
export const time = (at: number) => hourMinute.format(at * 1000);

/** Engine text with a no-break space between each number and its unit, so "25 km" never breaks across lines. */
export const glueUnits = (text: string) => text.replace(/(\d) (km|min|s|h|%)(?!\w)/g, `$1${UNIT}$2`);

/** A file size: "820 B", "12 KB", "1.4 MB". */
export function bytes(n: number) {
  if (n < 1000) return `${n}${UNIT}B`;
  if (n < 1e6) return `${WHOLE.format(n / 1000)}${UNIT}KB`;
  return `${tenth.format(n / 1e6)}${UNIT}MB`;
}

/** A register distance to one decimal: "6.4 µm". */
export const um = (n: number) => `${tenth.format(n)}${UNIT}µm`;

/** A `code` span in agent text, as both the text normaliser and the inline renderer read it. */
export const CODE_SPAN = /`[^`\n]+`/;

// Built from code points, since the dash itself may not appear in the source.
const EM_DASH = new RegExp(`\\s*${String.fromCharCode(0x2014)}\\s*`, "g");
const SPACED_EN_DASH = new RegExp(` ${String.fromCharCode(0x2013)} `, "g");

/** Typewriter quotes as typographic ones: an opening quote after a space or bracket, a closing one or an apostrophe elsewhere. */
const curl = (text: string) =>
  text
    .replace(/(^|[\s([{])"/g, "$1\u201c")
    .replace(/"/g, "\u201d")
    .replace(/(^|[\s([{])'/g, "$1\u2018")
    .replace(/'/g, "\u2019");

/**
 * Dashes used as punctuation read as commas: the interface never shows an em dash. Micrometres typed as "um" after a
 * number read as "µm". Quotes and apostrophes are set as typographic ones, except inside `code`.
 */
export const normalise = (text: string) =>
  text
    .replace(EM_DASH, ", ")
    .replace(SPACED_EN_DASH, ", ")
    .replace(/(\d) um\b/g, "$1\u00a0\u00b5m")
    .split(new RegExp(`(${CODE_SPAN.source})`))
    .map((part, i) => (i % 2 ? part : curl(part)))
    .join("");
