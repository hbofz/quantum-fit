import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { AgentText, keepHyphens, normalise } from "../../src/ui/text";

const html = (text: string) => renderToStaticMarkup(createElement(AgentText, { text }));

test("normalise turns dashes used as punctuation into commas", () => {
  expect(normalise("hubs \u2014 cost")).toBe("hubs, cost");
  expect(normalise("hubs\u2014cost")).toBe("hubs, cost");
  expect(normalise("Lyon \u2013 Marseille")).toBe("Lyon, Marseille");
  expect(normalise("25\u201330 km")).toBe("25\u201330 km");
});

test("normalise writes micrometres as \u00b5m after a number and leaves words alone", () => {
  expect(normalise("below the device's 5 um in both sections")).toBe("below the device\u2019s 5\u00a0\u00b5m in both sections");
  expect(normalise("spacing 6.4 um, then 5 um.")).toBe("spacing 6.4\u00a0\u00b5m, then 5\u00a0\u00b5m.");
  expect(normalise("a 5 umbrella, medium sites, um 5")).toBe("a 5 umbrella, medium sites, um 5");
});

test("normalise sets typographic quotes and apostrophes, but never inside code", () => {
  expect(normalise(`"The classical answer is better." The emulator's best ("two") samples.`)).toBe(
    "\u201cThe classical answer is better.\u201d The emulator\u2019s best (\u201ctwo\u201d) samples.",
  );
  expect(normalise("the 'grid' question, then `label_TPC = \"High\"` stays")).toBe("the \u2018grid\u2019 question, then `label_TPC = \"High\"` stays");
});

test("paragraphs split on blank lines", () => {
  expect(html("One.\n\nTwo.")).toBe("<p>One.</p><p>Two.</p>");
});

test("bold and code become elements", () => {
  expect(html("Read **two** files, `lanes.xlsx` first.")).toBe(
    "<p>Read <strong>two</strong> files, <code>lanes.xlsx</code> first.</p>",
  );
});

test("bullet and numbered lists, also straight after a heading line", () => {
  expect(html("**Files**\n- one\n- two")).toBe("<p><strong>Files</strong></p><ul><li>one</li><li>two</li></ul>");
  expect(html("1. first\n2. second")).toBe("<ol><li>first</li><li>second</li></ol>");
});

test("pipe tables become a table with a header row and numbers right-aligned", () => {
  const out = html("| | Classical |\n|---|---|\n| Hubs | 18 |\n| Spacing | ok |");
  expect(out).toContain('<table class="table">');
  expect(out).toContain("<th>Classical</th>");
  expect(out).toContain('<td class="num">18</td>');
  expect(out).toContain("<td>ok</td>");
});

test("units stay on the line with their number", () => {
  expect(html("within 25 km")).toBe("<p>within 25\u00a0km</p>");
});

test("markup in the text is shown as text, never run", () => {
  const out = html('<script>alert("x")</script> <b>bold</b>');
  expect(out).not.toContain("<script>");
  expect(out).not.toContain("<b>");
  expect(out).toContain("&lt;script&gt;");
});

test("keepHyphens holds hyphenated place names together and leaves the spaces to wrap", () => {
  const out = renderToStaticMarkup(createElement("p", null, ...keepHyphens("Rest Area near Saint-Égrève (3 km), Salon-de-Provence")));
  expect(out).toMatch(/<span class="[^"]*">Saint-Égrève<\/span> \(3 km\), <span class="[^"]*">Salon-de-Provence<\/span>/);
  expect(renderToStaticMarkup(createElement("p", null, ...keepHyphens("Fueling / Truck Stop near Vienne")))).toBe("<p>Fueling / Truck Stop near Vienne</p>");
});
