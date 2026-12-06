import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "vitest";

// Mechanical checks for the visual rules: anything here is a tell of a generated, templated interface.
// Every rule runs over the whole file, so a match may span lines; findings name the line where it starts.

type Rule = [RegExp, string];

const BANNED_FONTS = "Inter|Geist|Geist Mono|Space Grotesk|Instrument Serif|IBM Plex(?: Sans| Serif| Mono)?";

const NAMED_COLOURS =
  "aliceblue|antiquewhite|aqua|aquamarine|azure|beige|bisque|black|blanchedalmond|blue|blueviolet|brown|burlywood|" +
  "cadetblue|chartreuse|chocolate|coral|cornflowerblue|cornsilk|crimson|cyan|darkblue|darkcyan|darkgoldenrod|" +
  "darkgray|darkgreen|darkgrey|darkkhaki|darkmagenta|darkolivegreen|darkorange|darkorchid|darkred|darksalmon|" +
  "darkseagreen|darkslateblue|darkslategray|darkslategrey|darkturquoise|darkviolet|deeppink|deepskyblue|dimgray|" +
  "dimgrey|dodgerblue|firebrick|floralwhite|forestgreen|fuchsia|gainsboro|ghostwhite|gold|goldenrod|gray|green|" +
  "greenyellow|grey|honeydew|hotpink|indianred|indigo|ivory|khaki|lavender|lavenderblush|lawngreen|lemonchiffon|" +
  "lightblue|lightcoral|lightcyan|lightgoldenrodyellow|lightgray|lightgreen|lightgrey|lightpink|lightsalmon|" +
  "lightseagreen|lightskyblue|lightslategray|lightslategrey|lightsteelblue|lightyellow|lime|limegreen|linen|" +
  "magenta|maroon|mediumaquamarine|mediumblue|mediumorchid|mediumpurple|mediumseagreen|mediumslateblue|" +
  "mediumspringgreen|mediumturquoise|mediumvioletred|midnightblue|mintcream|mistyrose|moccasin|navajowhite|navy|" +
  "oldlace|olive|olivedrab|orange|orangered|orchid|palegoldenrod|palegreen|paleturquoise|palevioletred|papayawhip|" +
  "peachpuff|peru|pink|plum|powderblue|purple|rebeccapurple|red|rosybrown|royalblue|saddlebrown|salmon|sandybrown|" +
  "seagreen|seashell|sienna|silver|skyblue|slateblue|slategray|slategrey|snow|springgreen|steelblue|tan|teal|" +
  "thistle|tomato|turquoise|violet|wheat|white|whitesmoke|yellow|yellowgreen";

const EVERYWHERE: Rule[] = [
  [/\u2014|&mdash;|&#8212;|&#x2014;|\\u2014|\\u\{2014\}/gi, "em dash"],
  [/[\u2192\u2794]|&rarr;|&#8594;|&#x2192;|&#10132;|&#x2794;|\\u2192|\\u2794|\\u\{2192\}|\\u\{2794\}/gi, "arrow character"],
  [/text-transform\s*:\s*uppercase|textTransform["']?\s*:\s*["'`]uppercase/gi, "uppercase text"],
  [/small-caps/gi, "small caps"],
  [/transition(?:-property|Property)?["']?\s*:\s*["'`]?[^;"'`{}]*?\ball\b/g, "transition on all properties"],
  [/backdrop-filter|backdropFilter/g, "backdrop filter"],
  [/(?:linear|radial|conic)-gradient\(/g, "gradient"],
  [/text-shadow|textShadow|drop-shadow\(/g, "glow"],
  [/#(?:667eea|764ba2|6366f1|8b5cf6)\b/gi, "purple or indigo"],
  [/@fontsource(?:-variable)?\/(?:inter|geist(?:-mono)?|space-grotesk|instrument-serif|ibm-plex[\w-]*)\b/gi, "banned typeface"],
  [/(?:from\s+|import\s*\(?\s*)["']geist(?:\/[^"']*)?["']|\bgeist\/font\b/gi, "banned typeface"],
  [new RegExp(`family=(?:${BANNED_FONTS.replaceAll(" ", "(?:\\+|%20| )")})\\b`, "gi"), "banned typeface"],
  [new RegExp(`(?:font(?:-?family)?|--font-[\\w-]+)["']?\\s*:[^;}\\n]*?\\b(?:${BANNED_FONTS})\\b`, "gi"), "banned typeface"],
  [/(?![\u00a9\u00ae\u2122])\p{Extended_Pictographic}/gu, "emoji"],
  [/\u00b7|&middot;|&#183;|&#xb7;|\\u00b7|\\u\{b7\}/gi, "middle dot"],
];
const RAW_COLOUR: Rule[] = [
  [/\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix)\(/gi, "raw colour outside tokens"],
  [
    new RegExp(
      `(?:color|background|border|outline|fill|stroke|shadow|decoration|caret|accent)[\\w-]*["']?\\s*[:=]\\s*` +
        `[{"'\`]?[^;"'\`{}\\n]*?\\b(?:${NAMED_COLOURS})\\b`,
      "gi",
    ),
    "named colour outside tokens",
  ],
];
// a bare colour name as a string, as in a map style expression; capitalised words are place names ("Orange")
const NAMED_COLOUR_LITERAL: Rule = [new RegExp(`(["'\`])(?:${NAMED_COLOURS})\\1`, "g"), "named colour outside tokens"];
const SCRIPT_ONLY: Rule[] = [
  [/>\s*(?:Continue|Submit|Get started)\s*</g, "generic button label"],
  [/(["'`])(?:Continue|Submit|Get started)\1/g, "generic button label"],
  [/How can I help/gi, "generic assistant opening"],
  [/box-?[sS]hadow/g, "box-shadow outside the popover rule"],
];

const HEX = /(?<![\w&.#-])#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])/gi;
const NEUTRAL_LINES = new Set(["line", "line-strong", "well-line"]);

const lineOf = (text: string, index: number) => text.slice(0, index).split("\n").length;

/** CSS rule bodies with their selectors and start offsets; nested at-rule wrappers are skipped. */
function rules(text: string) {
  return [...text.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
    selectors: m[1]
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .split(",")
      .map((s) => s.trim()),
    body: m[2],
    start: m.index! + m[1].length,
  }));
}

/** The body of each @keyframes block, braces balanced; works on CSS and on CSS inside template strings. */
function keyframes(text: string) {
  const found: { body: string; start: number }[] = [];
  for (const m of text.matchAll(/@keyframes\s+[\w-]+\s*\{/g)) {
    let depth = 1;
    let i = m.index! + m[0].length;
    while (i < text.length && depth > 0) depth += text[i] === "{" ? 1 : text[i] === "}" ? -1 : 0, i++;
    found.push({ body: text.slice(m.index! + m[0].length, i - 1), start: m.index! });
  }
  return found;
}

export function scan(text: string, path: string): string[] {
  const p = path.replaceAll("\\", "/");
  const isTokens = p.endsWith("styles/tokens.css");
  const isColour = p.endsWith("styles/color.ts");
  const isBase = p.endsWith("styles/base.css");
  const isCss = p.endsWith(".css");
  const findings: string[] = [];
  const add = (index: number, what: string) => findings.push(`${path}:${lineOf(text, index)}: ${what}`);

  const all = [
    ...EVERYWHERE,
    ...(isTokens || isColour ? [] : RAW_COLOUR),
    ...(isCss ? [] : SCRIPT_ONLY),
    ...(isCss || isColour ? [] : [NAMED_COLOUR_LITERAL]),
  ];
  for (const [re, what] of all) for (const m of text.matchAll(re)) add(m.index!, what);

  if (!isTokens && !isColour)
    for (const m of text.matchAll(HEX)) {
      const before = text.slice(Math.max(0, m.index! - 24), m.index!);
      const after = text.slice(m.index! + m[0].length);
      if (/(?:href|to)\s*=\s*\{?["'`]$|querySelector(?:All)?\(\s*["'`]$|url\(\s*["']?$/.test(before)) continue; // a fragment, id or url(#id)
      if (isCss && /^[^;{}]*\{/.test(after)) continue; // an id selector, not a value
      add(m.index!, "raw colour outside tokens");
    }

  for (const m of text.matchAll(/letter-?[sS]pacing["']?\s*:\s*["'`]?(-?\d*\.?\d+)(em|rem|px)?/g)) {
    const em = m[2] === "em" || m[2] === "rem" ? Number(m[1]) : Number(m[1]) / 14; // unitless in a style object is px
    if (em > 0.02) add(m.index!, "letter-spacing above 0.02em");
  }

  for (const m of text.matchAll(/border-?(?:left|inline-?start|Left|InlineStart)["']?\s*:\s*["'`]?(\d*\.?\d+)px\s+solid\s+var\(--([\w-]+)\)/g))
    if (Number(m[1]) >= 2 || !NEUTRAL_LINES.has(m[2])) add(m.index!, "left-border stripe");
  for (const m of text.matchAll(/border-?(?:left|inline-?start|Left|InlineStart)-?[cC]olor["']?\s*:\s*["'`]?var\(--([\w-]+)\)/g))
    if (!NEUTRAL_LINES.has(m[1])) add(m.index!, "left-border stripe");

  for (const k of keyframes(text)) {
    const props = [...k.body.matchAll(/([a-zA-Z-]+)\s*:/g)].map((m) => m[1]);
    if (props.some((name) => name !== "opacity")) add(k.start, "keyframes animating more than opacity");
  }

  // interface wording is typeset: an apostrophe inside a word in copy.ts is the typographic one (comments aside)
  if (p.endsWith("src/copy.ts")) {
    const code = text.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, (m) => m.replace(/[^\n]/g, " "));
    for (const m of code.matchAll(/\p{L}'\p{L}/gu)) add(m.index!, "typewriter apostrophe in interface copy");
  }

  if (isCss) {
    for (const r of rules(text)) {
      for (const m of r.body.matchAll(/box-shadow|var\(--font-mono\)/g)) {
        const at = r.start + m.index!;
        if (m[0] === "box-shadow" && !isTokens && !r.selectors.every((s) => s === ".popover"))
          add(at, "box-shadow outside the popover rule");
        if (m[0] !== "box-shadow" && !(isBase && r.selectors.every((s) => ["code", "pre", ".id"].includes(s))))
          add(at, "mono outside code, pre and .id");
      }
    }
  } else for (const m of text.matchAll(/var\(--font-mono\)/g)) add(m.index!, "mono outside code, pre and .id");

  return findings;
}

const BASE = "web/src/styles/base.css";

test.each([
  // [text, path, findings], a violation then its near miss for each rule
  ["\u00a9 OpenStreetMap \u00ae \u2122", "x.tsx", 0],
  ['const a = "The engine\'s own figures";', "web/src/copy.ts", 1],
  ['const a = "The engine\u2019s own figures"; // the engine\'s', "web/src/copy.ts", 0],
  ['const a = "The engine\'s own figures";', "web/src/ui/x.ts", 0],
  ["\u{1F680}", "x.tsx", 1],
  ["oklch(0.5 0.1 255)", "web/src/styles/color.ts", 0],
  ["a\nb \u2014 c", "x.ts", 1],
  ["Lyon &mdash; Marseille", "x.tsx", 1],
  ["Lyon &#8212; Marseille", "x.tsx", 1],
  ['"Lyon \\u2014 Marseille"', "x.ts", 1],
  ["Lyon - Marseille, 25\u201330 km", "x.tsx", 0],
  ["Show routes \u2192", "x.tsx", 1],
  ["Show routes &rarr;", "x.tsx", 1],
  ["Show routes", "x.tsx", 0],
  ["a { text-transform: uppercase }", "x.css", 1],
  ["a { text-transform: none }", "x.css", 0],
  ["a { font-variant: small-caps }", "x.css", 1],
  ["a { letter-spacing: 0.08em }", "x.css", 1],
  ["a { letter-spacing: -0.01em }", "x.css", 0],
  ["style={{ letterSpacing: 2 }}", "x.tsx", 1],
  ["style={{ letterSpacing: 0.2 }}", "x.tsx", 0],
  ['style={{ letterSpacing: "0.1em" }}', "x.tsx", 1],
  ["a { transition: all 0.2s }", "x.css", 1],
  ["a { transition: opacity 120ms,\n    all 200ms; }", "x.css", 1],
  ['style={{ transition: "opacity 1s, all 1s" }}', "x.tsx", 1],
  ["a { transition: opacity 120ms, background-color 120ms }", "x.css", 0],
  ["a { transition-property: all }", "x.css", 1],
  ["a { backdrop-filter: blur(8px) }", "x.css", 1],
  ["a { background: linear-gradient(red, blue) }", "x.css", 2],
  ["a { text-shadow: 0 0 4px var(--live) }", "x.css", 1],
  ["a { filter: drop-shadow(0 0 4px var(--live)) }", "x.css", 1],
  ["a { filter: grayscale(1) }", "x.css", 0],
  ["#6366F1", "web/src/styles/tokens.css", 1],
  ['font-family: "Inter", sans-serif', "x.css", 1],
  ["a { font: 500 14px/1.4 Inter, sans-serif }", "x.css", 1],
  ["a { font: 500 14px/1.4 var(--font-sans) }", "x.css", 0],
  ['<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600">', "x.tsx", 1],
  ['<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk">', "x.tsx", 1],
  ['<link href="https://fonts.googleapis.com/css2?family=Archivo&family=Interstate">', "x.tsx", 0],
  ['import { GeistSans } from "geist/font/sans";', "x.tsx", 1],
  ['import "geist";', "x.tsx", 1],
  ['import { geistLike } from "./geistic";', "x.tsx", 0],
  ['const kind = "inter";', "x.ts", 0],
  ["a { font-family: inter, sans-serif }", "x.css", 1],
  ['import "@fontsource/inter";', "x.tsx", 1],
  ['import "@fontsource-variable/Geist";', "x.tsx", 1],
  ['import "@fontsource-variable/archivo/wdth.css";', "x.tsx", 0],
  ["Interactive map, inter-city lanes, Geistlich", "x.tsx", 0],
  ['<p>"Interactive" view</p>', "x.tsx", 0],
  ["Proof of value \u00b7 Draft", "x.tsx", 1],
  ["Proof of value &middot; Draft", "x.tsx", 1],
  ["{stage} \u00b7 {mode}", "x.tsx", 1],
  ['parts.join(" \u00b7 ")', "x.ts", 1],
  ["`${a}\u00b7${b}`", "x.ts", 1],
  ["Proof of value &#xB7; Draft", "x.tsx", 1],
  ['parts.join(" \\u00b7 ")', "x.ts", 1],
  ["Proof of value, draft \u2022 bullet", "x.tsx", 0],
  ["a { border-left: 2px solid var(--decision) }", "x.css", 1],
  ['style={{ borderLeft: "3px solid var(--line)" }}', "x.tsx", 1],
  ["a { border-left-color: var(--quantum) }", "x.css", 1],
  ["a { border-left: 1px solid var(--line) }", "x.css", 0],
  ["a { color: oklch(0.5 0.1 255) }", "x.css", 1],
  ["a { color: oklab(0.5 0.1 0.1) }", "x.css", 1],
  ["a { color: lch(50 30 255) }", "x.css", 1],
  ["a { color: hwb(255 10% 10%) }", "x.css", 1],
  ["a { color: color-mix(in oklch, var(--text) 80%, var(--bg)) }", "x.css", 1],
  ["const width = label(x) + parseOklch(y);", "x.ts", 0],
  ["a { color: purple }", "x.css", 1],
  ["a { border: 1px solid indigo }", "x.css", 1],
  ['style={{ color: "red" }}', "x.tsx", 2],
  ['<path fill="white" />', "x.tsx", 2],
  ["a { background: transparent; color: currentColor; white-space: nowrap }", "x.css", 0],
  ['<Hub style={{ color: "var(--classical)" }} /> Red Hill depot', "x.tsx", 0],
  ["a { color: #fff }", "x.css", 1],
  ['<path fill="url(#fade)" />', "x.tsx", 0],
  ["a { mask: url(#add) }", "x.css", 0],
  ['["case", ["get", "quantum"], "purple", "olive"]', "x.ts", 2],
  ['{ "line-color": "red" }', "x.ts", 2],
  ['const note = "purple line"; const tone = "warm";', "x.ts", 0],
  ['const places = [["Orange", 4.81, 44.14], ["Lyon", 4.84, 45.76]];', "x.ts", 0],
  ['const tone = "orange";', "x.ts", 1],
  ['style={{ color: "#fade" }}', "x.tsx", 1],
  ['<a href="#add">', "x.tsx", 0],
  ["#fade { opacity: 1 }", "x.css", 0],
  ["this.#fade = 1;", "x.ts", 0],
  ["a { box-shadow: 0 0 1px }", "x.css", 1],
  ["a { box-shadow: var(--shadow-pop) }", BASE, 1],
  [".not-popover { box-shadow: var(--shadow-pop) }", BASE, 1],
  [".popover { box-shadow: var(--shadow-pop) }", BASE, 0],
  ['style={{ boxShadow: "var(--shadow-pop)" }}', "x.tsx", 1],
  [".chip { font-family: var(--font-mono) }", BASE, 1],
  ["code .chip { font-family: var(--font-mono) }", BASE, 1],
  ["code, pre, .id { font-family: var(--font-mono) }", BASE, 0],
  ["code { font-family: var(--font-mono) }", "x.css", 1],
  ['style={{ fontFamily: "var(--font-mono)" }}', "x.tsx", 1],
  ["@keyframes a { to { transform: scale(1.1) } }", "x.css", 1],
  ["const css = `@keyframes a { to { translate: 0 4px } }`;", "x.tsx", 1],
  ["@keyframes a { from { opacity: 1 } to { opacity: 0.35 } }", "x.css", 0],
  ["<button>Submit</button>", "x.tsx", 1],
  ['<button className="btn primary">\n  Continue\n</button>', "x.tsx", 1],
  ['const label = "Get started";', "x.ts", 1],
  ["<button>Submit the plan</button>", "x.tsx", 0],
  ['<button className="btn">\n  Continue with the classical answer\n</button>', "x.tsx", 0],
  ["<h1>How can I help you today?</h1>", "x.tsx", 1],
  ["a { content: 'Continue' }", "x.css", 0],
])("scan(%j, %s) has %d findings", (text, path, count) => {
  expect(scan(text, path)).toHaveLength(count);
});

test("findings name the file and the line where the match starts", () => {
  expect(scan("a\nb \u2014 c", "x.ts")).toEqual(["x.ts:2: em dash"]);
  expect(scan('<button>\n  Continue\n</button>', "x.tsx")).toEqual(["x.tsx:1: generic button label"]);
});

test("this file is plain ASCII, so it holds no literal em dash or middle dot", () => {
  const own = readFileSync(fileURLToPath(import.meta.url), "utf8");
  expect(own.match(/[^\x00-\x7f]/g)).toBeNull();
});

const SRC = fileURLToPath(new URL("../../src/", import.meta.url));

test("sources follow the design rules", () => {
  const files = readdirSync(SRC, { recursive: true, encoding: "utf8" }).filter((f) => /\.(ts|tsx|css)$/.test(f));
  expect(files).toContain(join("styles", "tokens.css"));
  const root = join(SRC, "../..");
  const findings = files.flatMap((f) => scan(readFileSync(join(SRC, f), "utf8"), relative(root, join(SRC, f))));
  expect(findings).toEqual([]);
});
