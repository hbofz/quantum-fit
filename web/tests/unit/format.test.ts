import { expect, test } from "vitest";
import { clock, count, date, duration, elapsed, glueUnits, km, pct, time, usd } from "../../src/format";

// A no-break space separates a number from its unit.
const u = "\u00a0";

test.each([
  [25, `25${u}km`],
  [25.4, `25${u}km`],
  [0.4, `0.4${u}km`],
  [9.4, `9.4${u}km`],
  [9.96, `10${u}km`],
  [1234, `1,234${u}km`],
])("km(%d)", (n, out) => expect(km(n)).toBe(out));

test.each([
  [0.972, "97.2%"],
  [1, "100%"],
  [0.5, "50%"],
  [0.9996, "99.9%"],
  [0.99999, "99.9%"],
])("pct(%d)", (x, out) => expect(pct(x)).toBe(out));

test.each([
  [785, "13:05"],
  [0, "00:00"],
  [59.6, "01:00"],
  [1505, "01:05"],
])("clock(%d)", (min, out) => expect(clock(min)).toBe(out));

test.each([
  [48, `48${u}s`],
  [108, `1${u}min 48${u}s`],
  [65, `1${u}min 05${u}s`],
  [3720, `1${u}h 02${u}min`],
  [3725, `1${u}h 02${u}min`],
])("duration(%d)", (s, out) => expect(duration(s)).toBe(out));

test.each([
  [108, "01:48"],
  [3725, "1:02:05"],
  [0, "00:00"],
])("elapsed(%d)", (s, out) => expect(elapsed(s)).toBe(out));

test.each([
  [0.84, "$0.84"],
  [4, "$4.00"],
])("usd(%d)", (x, out) => expect(usd(x)).toBe(out));

test("count", () => {
  expect(count(1, "hub", "hubs")).toBe("1 hub");
  expect(count(12, "hub", "hubs")).toBe("12 hubs");
  expect(count(0, "hub", "hubs")).toBe("0 hubs");
  expect(count(1200, "truck", "trucks")).toBe("1,200 trucks");
});

test("date and time read epoch seconds in the viewer's time zone", () => {
  const at = new Date(2026, 10, 12, 14, 2, 30).getTime() / 1000;
  expect(date(at)).toBe("12 Nov 2026");
  expect(time(at)).toBe("14:02");
});

test("glueUnits keeps engine numbers with their units", () => {
  expect(glueUnits("hubs at least 25 km apart, queued 5 s, ran 2 min, 1 h")).toBe(
    `hubs at least 25${u}km apart, queued 5${u}s, ran 2${u}min, 1${u}h`,
  );
  expect(glueUnits("Rest Area near Valence (19 km)")).toBe(`Rest Area near Valence (19${u}km)`);
  expect(glueUnits("better by 9 % overall")).toBe(`better by 9${u}% overall`);
  expect(glueUnits("18 hubs, 3 sections, 10 kmh, 2 shots")).toBe("18 hubs, 3 sections, 10 kmh, 2 shots");
});
