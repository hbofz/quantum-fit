import type { ReactNode } from "react";
import { CODE_SPAN, glueUnits, normalise } from "../format";

export { normalise };
import s from "./text.module.css";

/** A place name that wraps between words but never inside a hyphenated name such as Saint-Marcellin or Saint-Égrève. */
export const keepHyphens = (name: string): ReactNode[] =>
  name.split(/(\S*\p{L}-\p{L}\S*)/u).map((part, i) => (i % 2 ? <span key={i} className={s.nowrap}>{part}</span> : part));

/** One line of engine or agent text, ready to show. */
export const plain = (text: string) => glueUnits(normalise(text));

/** Bold and code spans; everything else stays text, so markup in the input is shown, never run. */
function inline(text: string): ReactNode[] {
  return text.split(new RegExp(`(\\*\\*[^*]+\\*\\*|${CODE_SPAN.source})`)).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) return <code key={i}>{part.slice(1, -1)}</code>;
    return part;
  });
}

const BULLET = /^\s*[-*] /;
const NUMBERED = /^\s*\d+\. /;
const ROW = /^\s*\|/;
const RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const NUMBER = /^[-+]?[\d.,]+(\u00a0?(%|km|min|s|h))?$/;

type Run = { kind: "p" | "ul" | "ol" | "table"; lines: string[] };

const kindOf = (line: string): Run["kind"] =>
  BULLET.test(line) ? "ul" : NUMBERED.test(line) ? "ol" : ROW.test(line) ? "table" : "p";

const cells = (row: string) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

function Table({ lines }: { lines: string[] }) {
  const rows = lines.filter((l) => !RULE.test(l)).map(cells);
  const headed = lines.length > 1 && RULE.test(lines[1]);
  const head = headed ? rows[0] : undefined;
  const body = headed ? rows.slice(1) : rows;
  const cell = (c: string, i: number, Tag: "td" | "th") => (
    <Tag key={i} className={NUMBER.test(c) ? "num" : undefined}>
      {inline(c)}
    </Tag>
  );
  return (
    <div className="table-wrap">
      <table className="table">
        {head ? (
          <thead>
            <tr>{head.map((c, i) => cell(c, i, "th"))}</tr>
          </thead>
        ) : null}
        <tbody>
          {body.map((r, i) => (
            <tr key={i}>{r.map((c, j) => cell(c, j, "td"))}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * Agent text as React elements: paragraphs split on blank lines, "- " and "1. " lists, pipe tables, **bold** and
 * `code`. Anything else stays plain text. A tail, such as a caret, ends the last paragraph or list item.
 */
export function AgentText({ text, className, tail }: { text: string; className?: string; tail?: ReactNode }) {
  const runs: Run[] = [];
  for (const block of plain(text).split(/\n\s*\n/)) {
    let last: Run | undefined;
    for (const line of block.split("\n")) {
      if (!line.trim()) continue;
      const kind = kindOf(line);
      if (last?.kind === kind) last.lines.push(line);
      else runs.push((last = { kind, lines: [line] }));
    }
  }
  const nodes = runs.map((r, i) => {
    const end = (last: boolean) => (last && i === runs.length - 1 ? tail : null);
    switch (r.kind) {
      case "p":
        return (
          <p key={i}>
            {inline(r.lines.join(" "))}
            {end(true)}
          </p>
        );
      case "ul":
        return (
          <ul key={i}>
            {r.lines.map((l, j) => (
              <li key={j}>
                {inline(l.replace(BULLET, ""))}
                {end(j === r.lines.length - 1)}
              </li>
            ))}
          </ul>
        );
      case "ol":
        return (
          <ol key={i}>
            {r.lines.map((l, j) => (
              <li key={j}>
                {inline(l.replace(NUMBERED, ""))}
                {end(j === r.lines.length - 1)}
              </li>
            ))}
          </ol>
        );
      case "table":
        return <Table key={i} lines={r.lines} />;
    }
  });
  // a table has no last line to end, so the tail follows it
  const after = runs.length && runs.at(-1)!.kind !== "table" ? null : tail;
  return className ? (
    <div className={`${s.prose} ${className}`}>
      {nodes}
      {after}
    </div>
  ) : (
    <>
      {nodes}
      {after}
    </>
  );
}
