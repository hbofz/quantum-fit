import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import * as copy from "../../src/copy";
import { figure } from "../../src/format";
import { QuantumRecord } from "../../src/session/QuantumRecord";
import { bestCounts, bestRows, detuningAt, firstFocus, frame, mismatchKinds, pchip, placeNames, project, READINGS_SHOWN, readingShape, shownRows } from "../../src/session/record";
import type { QuantumRecordData } from "../../src/session/types";

const load = (name: string): QuantumRecordData =>
  JSON.parse(readFileSync(new URL(`../fixtures/record-${name}.json`, import.meta.url), "utf8"));
const DEPOTS = load("depots");
const UNWEIGHTED = load("depots-unweighted");
const DOWNLINK = load("downlink");
const PORTFOLIO = load("portfolio");

// qfit/quantum/register.py
const OMEGA = [1e-9, 4.850055051963065, 12.566370614359172, 11.882582923954192, 1e-9];
const DELTA = [-125.66370614359172, -23.735663070454464, 2.429518510655143, 13.330733571729787, 31.06390344878028];

const spaced = (text: string) => text.replaceAll(" ", " ");

test("pchip matches pulser's samples", () => {
  expect(pchip(OMEGA, 1500 / 3999)).toBeCloseTo(9.4565, 2);
  expect(pchip(DELTA, 500 / 3999)).toBeCloseTo(-62.4152, 2);
  OMEGA.forEach((v, k) => expect(pchip(OMEGA, k / 4)).toBeCloseTo(v, 9));
  DELTA.forEach((v, k) => expect(pchip(DELTA, k / 4)).toBeCloseTo(v, 9));
});

test("project matches the server's plane", () => {
  const plane = project(DEPOTS.record)!;
  const { items, conflicts } = DEPOTS.record;
  const at = Object.fromEntries(items.map((it, k) => [it.id, plane[k]]));
  const pairs = new Set(conflicts.pairs.map(([a, b]) => [a, b].sort().join("|")));
  for (let i = 0; i < items.length; i++)
    for (let j = i + 1; j < items.length; j++) {
      const [a, b] = [items[i].id, items[j].id];
      const d = Math.hypot(at[a][0] - at[b][0], at[a][1] - at[b][1]);
      if (pairs.has([a, b].sort().join("|"))) expect(d).toBeLessThan(conflicts.radius!);
      else expect(d).toBeGreaterThanOrEqual(conflicts.radius!);
    }
  expect(project(DOWNLINK.record)).toBeNull();
});

test("frame of one point has room", () => {
  const f = frame([[3, 4]], 10);
  expect(f.w).toBe(20);
  expect(f.h).toBe(20);
  expect(f.x([3, 4])).toBe(10);
  expect(f.y([3, 4])).toBe(10);
  // y points north on the plane, down on the screen
  const g = frame([[0, 0], [10, 10]], 1);
  expect(g.y([10, 10])).toBeLessThan(g.y([0, 0]));
});

test("the focused atom's detuning ends lower by its local weight", () => {
  const p = DEPOTS.record.pulse;
  for (const k of [0, 5, 11]) expect(detuningAt(p, k, 1)).toBeCloseTo(pchip(p.detuning, 1) - p.local_weights![k] * p.local_depth!, 9);
  const q = UNWEIGHTED.record.pulse;
  expect(detuningAt(q, 5, 1)).toBe(pchip(q.detuning, 1));
});

test("readings list items above 24 atoms", () => {
  expect(readingShape(24)).toBe("bits");
  expect(readingShape(25)).toBe("list");
});

test("facts line in words", () => {
  const depots = spaced(copy.site.record.facts(DEPOTS));
  for (const part of ["Pasqal emu-sv on this server", "12 atoms", "500 readings", "weights through local detuning"]) expect(depots).toContain(part);
  expect(depots).not.toMatch(/[·%]/);
  expect(depots).not.toContain("bond dimension");
  const mps = spaced(
    copy.site.record.facts({
      ...DOWNLINK,
      backend: "local",
      emulator: "emu-mps",
      approximate: true,
      settings: { max_bond_dim: 32, precision: 1e-4, dt: 20 },
      facts: { ...DOWNLINK.facts, weights_in_problem: true, weights_used_in_quantum_run: true },
    }),
  );
  expect(mps.startsWith("Pasqal emu-mps on this server, approximate, bond dimension 32, 30 atoms")).toBe(true);
  expect(mps).toContain("weights through local detuning");
  expect(mps.match(/approximate/g)).toHaveLength(1);
  expect(copy.site.record.facts({ ...DEPOTS, emulator: "QuTiP exact", approximate: undefined, settings: undefined }).startsWith("Exact emulation on this server")).toBe(true);
  expect(copy.site.record.facts({ ...DEPOTS, emulator: "EMU_FUTURE" }).startsWith("EMU_FUTURE")).toBe(true);
  expect(depots).not.toContain("Pasqal batch");
  const downlink = spaced(copy.site.record.facts(DOWNLINK));
  expect(downlink).toContain("Pasqal cloud emulator (EMU_MPS)");
  expect(downlink).toContain("no weights");
  expect(downlink).toContain("queued 41 s, ran 2 min 08 s");
  expect(downlink).not.toContain("Pasqal batch");
  const cloud = copy.site.record.facts({ ...DOWNLINK, batch_id: "8f3c2a91-77d0-4b2e-9a51-0c6e5f1d2b3a" });
  expect(cloud.endsWith(", Pasqal batch 8f3c2a91")).toBe(true);
  expect(copy.site.record.facts({ ...DEPOTS, replayed: true })).toContain("replayed from an earlier run");
});

test("the best rows are marked", () => {
  for (const data of [DEPOTS, UNWEIGHTED, DOWNLINK]) {
    const { rows, best } = data.record.readings;
    const marked = bestRows(rows, best);
    rows.forEach((r, i) => {
      if (marked[i]) expect([...r.items].sort()).toEqual([...best.items].sort());
    });
  }
  expect(bestRows(DEPOTS.record.readings.rows, DEPOTS.record.readings.best).some(Boolean)).toBe(true);
});

test("the best reading is pinned under the most frequent when it is not among them", () => {
  const shown = shownRows(DEPOTS.record.readings);
  expect(shown).toHaveLength(READINGS_SHOWN + 1);
  expect(shown.slice(0, READINGS_SHOWN).some((x) => x.best || x.pinned)).toBe(false);
  const last = shown.at(-1)!;
  expect(last.pinned && last.best).toBe(true);
  expect([...last.row.items].sort()).toEqual([...DEPOTS.record.readings.best.items].sort());
  const { rows, best } = DEPOTS.record.readings;
  const marked = bestRows(rows, best);
  expect(last.row.count).toBe(Math.max(...rows.filter((_, i) => marked[i]).map((r) => r.count)));
  // a best row already shown is not repeated, and a run with no row holding the best set pins nothing
  expect(shownRows(UNWEIGHTED.record.readings).some((x) => x.pinned)).toBe(false);
  const none = { ...DOWNLINK.record.readings, best: { ...DOWNLINK.record.readings.best, items: ["none"] } };
  expect(shownRows(none)).toHaveLength(READINGS_SHOWN);
});

test("the bitstrings facts claim distinct bitstrings only when the rows hold every reading", () => {
  expect(DEPOTS.record.readings.rows.reduce((n, r) => n + r.count, 0)).toBe(500);
  expect(copy.site.record.readingsFacts(DEPOTS.record.readings, 12)).toBe("500 readings, 86 distinct bitstrings, 12 most frequent shown");
  expect(DOWNLINK.record.readings.rows.reduce((n, r) => n + r.count, 0)).toBeLessThan(500);
  expect(copy.site.record.readingsFacts(DOWNLINK.record.readings, 12)).toBe("256 most frequent of 500 readings kept, 12 most frequent shown");
});

test("a run weighted through local detuning first focuses an item with a local weight", () => {
  expect(DEPOTS.record.pulse.local_weights![0]).toBe(0);
  expect(firstFocus(DEPOTS)).toBe(1);
  expect(firstFocus(UNWEIGHTED)).toBe(0);
  expect(firstFocus(DOWNLINK)).toBe(0);
});

test("times seen shows the share of all readings", () => {
  const row = DEPOTS.record.readings.rows[0];
  expect(row.count).toBe(64);
  expect(copy.site.record.seen(row.count, DEPOTS.record.readings.shots)).toBe("64, 12.8%");
  expect(copy.site.record.seen(30, 500)).toBe("30, 6.0%");
});

test("mismatch fact", () => {
  const pair = { a: "derby", b: "nottingham", conflict: true, blockaded: false, distance: 21.3, distance_um: 6.82 };
  expect(spaced(copy.site.record.mismatch(pair, "Derby", "Nottingham", "km"))).toBe(
    "Derby and Nottingham, 21.3 km apart, conflict; atoms 6.82 µm apart, outside the blockade",
  );
  expect(spaced(copy.site.record.mismatch({ ...pair, distance: null, conflict: false, blockaded: true }, "P01", "P04", null))).toBe(
    "P01 and P04, no conflict; atoms 6.82 µm apart, inside the blockade",
  );
});

test("figure groups thousands and keeps at most the digits asked for", () => {
  expect(figure(4200)).toBe("4,200");
  expect(figure(6.402675)).toBe("6.4");
  expect(figure(12.566)).toBe("12.57");
  expect(figure(0.16006, 3)).toBe("0.16");
  expect(figure(-125.66)).toBe("−125.66");
});

const t = copy.site.record;
const page = (data: QuantumRecordData) => renderToStaticMarkup(createElement(QuantumRecord, { data, title: "Quantum run 1" }));

test("the register tells its two kinds of mismatch apart and keys only the kinds it has", () => {
  const { outside, unwanted } = mismatchKinds(DOWNLINK.record.register.mismatched);
  expect(outside.map((m) => `${m.a} ${m.b}`)).toEqual(["P06 P09", "P14 P16"]);
  expect(unwanted).toHaveLength(8);
  expect(unwanted.every((m) => m.blockaded && !m.conflict)).toBe(true);
  const downlink = page(DOWNLINK);
  expect(downlink).toContain(t.conflictOutside);
  expect(downlink).toContain(t.blockadeNoConflict);
  expect(downlink).toContain('stroke-dasharray="4 3"');
  expect(downlink).toContain('stroke-dasharray="0.1 3.5"');
  const one = page({ ...DOWNLINK, record: { ...DOWNLINK.record, register: { ...DOWNLINK.record.register, mismatched: outside } } });
  expect(one).toContain(t.conflictOutside);
  expect(one).not.toContain(t.blockadeNoConflict);
  const depots = page(DEPOTS);
  expect(DEPOTS.record.register.mismatched).toHaveLength(0);
  expect(depots).not.toContain(t.conflictOutside);
  expect(depots).not.toContain(t.blockadeNoConflict);
});

test("the best set's count says what repair added", () => {
  expect(bestCounts(DEPOTS.record.readings)).toEqual({ after: 4, measured: 4 });
  expect(bestCounts(UNWEIGHTED.record.readings)).toEqual({ after: 256, measured: 10 });
  // the rows hold only the most frequent readings and none of them is the best set
  expect(bestCounts(DOWNLINK.record.readings)).toEqual({ after: 1, measured: null });
  expect(t.bestSeen(4, 4)).toBe("Best set, 4 readings after repair, 4\u00a0as\u00a0measured");
  expect(t.bestSeen(256, 10)).toBe("Best set, 256 readings after repair, 10\u00a0as\u00a0measured");
  expect(t.bestSeen(1, null)).toBe("Best set, 1 reading after repair");
  // every reading of the best set needed repair
  const rd = UNWEIGHTED.record.readings;
  const repaired = { ...rd, rows: rd.rows.map((r) => ({ ...r, kept: r.kept && r.count !== 10 })) };
  expect(bestCounts(repaired)).toEqual({ after: 256, measured: 0 });
  expect(t.bestSeen(256, 0)).toBe("Best set, 256 readings after repair, none\u00a0as\u00a0measured");
  expect(page(UNWEIGHTED)).toContain("Best set, 256 readings after repair, 10\u00a0as\u00a0measured");
  expect(page(DOWNLINK)).toContain("Best set, 1 reading after repair<");
});

test("the weights and score headers name what they hold", () => {
  expect(t.weightFact("weekly pallets")).toBe("weight: weekly pallets");
  expect(t.weightFact(null)).toBe("with weights");
  expect(t.scoreHeader(null, false)).toBe("Items kept");
  expect(t.scoreHeader(null, true)).toBe("Score");
  expect(t.scoreHeader("weekly pallets", true)).toBe("Weekly pallets");
});

/* Register names */

type Box = [number, number, number, number];
type Point = [number, number];
const meets = (a: Box, b: Box) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
const dot = ([x, y]: Point): Box => [x - 5, y - 5, x + 5, y + 5];
/** Each named atom's name box as placeNames lays them out: 12 px tall, 7 px beside the dot's centre or 13 px above or below it. */
const nameBoxes = (points: Point[], forms: number[][], places: ReturnType<typeof placeNames>) =>
  places.map((p, k): Box | null => {
    if (!p) return null;
    const [x, y] = points[k];
    const width = forms[k][p.form];
    const x0 = p.side === "right" ? x + 7 : p.side === "left" ? x - 7 - width : x - width / 2;
    const y0 = p.side === "above" ? y - 13 : p.side === "below" ? y + 13 : y;
    return [x0, y0 - 6, x0 + width, y0 + 6];
  });

test("two close atoms put their names on opposite sides, and the focused one is named first", () => {
  // the portfolio's Apple and Microsoft, 2 um apart at 10 px a micron, Apple near the right edge
  expect(placeNames([[336, 263], [316, 265]], [[45, 10], [10]], 0, 420)).toEqual([
    { side: "right", form: 0 },
    { side: "left", form: 0 },
  ]);
  // with no room on either side the unfocused atom goes unnamed; focused, it takes the room first
  const boxed: Point[] = [[200, 100], [215, 100], [230, 100]];
  expect(placeNames(boxed, [[10], [10], [10]], 0, 420)).toEqual([{ side: "left", form: 0 }, null, { side: "right", form: 0 }]);
  expect(placeNames(boxed, [[10], [10], [10]], 1, 420)[1]).not.toBeNull();
  // ringed by dots on every side, even the focused atom goes unnamed rather than hide one
  const ringed: Point[] = [[100, 100], [86, 100], [114, 100], [100, 87], [100, 113]];
  expect(placeNames(ringed, [[40, 10], [10], [10], [10], [10]], 0, 420)[0]).toBeNull();
  // a focused label with no room is shortened to the index before it would cover a dot or leave the plot
  const crowded: Point[] = [[200, 50], [182, 50], [200, 30], [200, 70]];
  expect(placeNames(crowded, [[60, 10], [10], [10], [10]], 0, 240)[0]).toEqual({ side: "right", form: 1 });
  // a name never leaves the plot: an atom at the right edge is named on its left
  expect(placeNames([[415, 50]], [[10]], 0, 420)).toEqual([{ side: "left", form: 0 }]);
});

test("no register name covers another atom's dot or another name, whatever is focused", () => {
  for (const [d, scale] of [[PORTFOLIO, 10], [PORTFOLIO, 5], [DEPOTS, 6], [DOWNLINK, 10], [DOWNLINK, 8], [DOWNLINK, 4.5], [DOWNLINK, 3]] as const) {
    const um = d.record.register.atoms_um;
    const lo = [Math.min(...um.map((p) => p[0])) - 4, Math.min(...um.map((p) => p[1])) - 4];
    const points = um.map(([x, y]): Point => [(x - lo[0]) * scale, (y - lo[1]) * scale]);
    const plotW = Math.max(...points.map((p) => p[0])) + 4 * scale;
    for (let focus = 0; focus < points.length; focus++) {
      const forms = points.map((_, k) => (k === focus ? [`${k + 1} ${d.record.items[k].label}`.length * 7 + 3, 17] : [`${k + 1}`.length * 6.6 + 3]));
      const places = placeNames(points, forms, focus, plotW);
      // only in the downlink's densest cluster at a phone's width can a focused name find nowhere clear to go
      if (d !== DOWNLINK || scale >= 8) expect(places[focus], `${d.job_id} at ${scale} px, focus ${focus + 1}`).not.toBeNull();
      const boxes = nameBoxes(points, forms, places);
      boxes.forEach((b, k) => {
        if (!b) return;
        const where = `${d.job_id} at ${scale} px, focus ${focus + 1}: name ${k + 1}`;
        expect(b[0], where).toBeGreaterThanOrEqual(0);
        expect(b[2], where).toBeLessThanOrEqual(plotW);
        points.forEach((p, j) => j === k || expect(meets(b, dot(p)), `${where} on dot ${j + 1}`).toBe(false));
        boxes.forEach((c, j) => j <= k || !c || expect(meets(b, c), `${where} on name ${j + 1}`).toBe(false));
      });
    }
  }
});
