import { describe, expect, test } from "vitest";
import { contrastRatio, oklchToSrgb, parseOklch } from "../../src/styles/color";
import { themeBlock, tokens as theme, tokensCss as css } from "./tokens";

const rgba = (css: string) => oklchToSrgb(...parseOklch(css));

test("light values also apply to a bare :root", () => {
  expect(css).toMatch(/:root\s*,\s*:root\[data-theme="light"\]\s*\{/);
});

test("the light and dark blocks define the same tokens", () => {
  const keys = (name: "light" | "dark") => Object.keys(themeBlock(name)!.tokens).sort();
  expect(keys("light").length).toBeGreaterThan(0);
  expect(keys("dark")).toEqual(keys("light"));
});

test("the tokens are the palette's values", () => {
  const light = theme("light");
  const dark = theme("dark");
  expect(light).toMatchObject({
    "--bg": "oklch(0.978 0.003 85)",
    "--signal": "oklch(0.55 0.17 38)",
    "--quantum": "oklch(0.48 0.13 250)",
    "--selected": "oklch(0.93 0.006 80)",
    "--line-strong": "oklch(0.63 0.01 75)",
  });
  expect(dark).toMatchObject({
    "--signal": "oklch(0.71 0.15 42)",
    "--selected": "oklch(0.27 0.006 80)",
    "--line-strong": "oklch(1 0 0 / 0.36)",
  });
  for (const t of [light, dark]) expect(t["--decision"]).toBe(t["--signal"]);
});

for (const name of ["light", "dark"] as const) {
  describe(name, () => {
    const t = theme(name);
    const pairs = (fgs: string[], bgs: string[], min: number) =>
      fgs.flatMap((fg) => bgs.map((bg) => [fg, bg, min] as const));

    test.each([
      ...pairs(["--text", "--text-2", "--text-3"], ["--bg", "--surface", "--surface-2"], 4.5),
      ...pairs(["--text", "--text-2"], ["--selected"], 4.5),
      ...pairs(["--signal", "--quantum", "--classical-text", "--ok", "--err"], ["--bg", "--surface"], 4.5),
      ...pairs(["--on-signal"], ["--signal", "--signal-press"], 4.5),
      // borders of pressable things
      ...pairs(["--line-strong"], ["--bg", "--surface", "--surface-2"], 3),
      ...pairs(["--classical", "--chart-3", "--chart-4", "--signal"], ["--surface", "--map-land"], 3),
    ])("%s on %s at least %d:1", (fg, bg, min) => {
      expect(t[fg], fg).toBeDefined();
      expect(t[bg], bg).toBeDefined();
      expect(contrastRatio(rgba(t[fg]), rgba(t[bg]))).toBeGreaterThanOrEqual(min);
    });
  });
}

test("colour maths matches known values", () => {
  const white = oklchToSrgb(1, 0, 0);
  expect(white.map((v) => Math.round(v * 255))).toEqual([255, 255, 255, 255]);
  expect(contrastRatio([0, 0, 0, 1], [1, 1, 1, 1])).toBeCloseTo(21, 5);
  // half-transparent black over white composites to mid grey
  expect(contrastRatio([0, 0, 0, 0.5], [1, 1, 1, 1])).toBeCloseTo(contrastRatio([0.5, 0.5, 0.5, 1], [1, 1, 1, 1]), 1);
  expect(parseOklch("oklch(0.5 0.1 255 / 0.4)")).toEqual([0.5, 0.1, 255, 0.4]);
  expect(parseOklch("oklch(1 0 0 / 0.08)")).toEqual([1, 0, 0, 0.08]);
});
