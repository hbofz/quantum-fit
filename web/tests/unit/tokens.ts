import { readFileSync } from "node:fs";

export const tokensCss = readFileSync(new URL("../../src/styles/tokens.css", import.meta.url), "utf8");

/** Each rule's selectors (comments dropped) and its custom properties, in file order. */
export const blocks = [...tokensCss.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => ({
  selectors: selector.split(",").map((s) => s.trim()),
  body,
  tokens: Object.fromEntries([...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map(([, k, v]) => [k, v.trim()])),
}));

/** The theme a selector applies in: dark only when it requires dark. */
const themeOf = (selector: string) => (selector.includes('[data-theme="dark"]') ? "dark" : "light");

/** The custom properties in force for a theme. */
export function tokens(theme: "light" | "dark"): Record<string, string> {
  const out: Record<string, string> = {};
  for (const b of blocks) if (b.selectors.some((s) => s === ":root" || themeOf(s) === theme)) Object.assign(out, b.tokens);
  return out;
}

/** A theme's own colour block, alone. */
export const themeBlock = (theme: "light" | "dark") => blocks.find((b) => b.selectors.includes(`:root[data-theme="${theme}"]`));
