import { useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from "react";
import * as copy from "../../copy";
import { Check, Chevron } from "../../ui/glyphs";
import s from "./outputs.module.css";
import { columnFits, footerRows, formatCell, sortRows, type Cell, type TableData } from "./table";

/** Rows drawn before the viewer asks for the rest. */
const FIRST = 1000;

type Sort = { column: number; dir: "asc" | "desc" } | null;

/** Which sides of a scrolled table still have columns out of view. */
function useOverflow() {
  const ref = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState({ left: false, right: false });
  useEffect(() => {
    const el = ref.current!;
    const update = () => {
      const left = el.scrollLeft > 1;
      const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
      setMore((had) => (had.left === left && had.right === right ? had : { left, right }));
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const sized = new ResizeObserver(update);
    sized.observe(el);
    if (el.firstElementChild) sized.observe(el.firstElementChild);
    return () => {
      el.removeEventListener("scroll", update);
      sized.disconnect();
    };
  }, []);
  const page = (dir: 1 | -1) => ref.current?.scrollBy({ left: dir * ref.current.clientWidth * 0.8, behavior: "smooth" });
  return { ref, more, page };
}

/** The width of the edge strip that marks more columns to the right (.edge in outputs.module.css). */
const STRIP = 36;
/** The narrowest room the pins may leave the scrolled columns before the key column comes off. */
const MIN_ROOM = 120;
const PHONE = "(max-width: 899px)";

/**
 * Each pinned column's left edge as --pin-0, --pin-1 and so on, measured from the header, and on a phone --room, the
 * width the pins and the right edge strip leave the scrolled columns. When the key column would leave less than
 * MIN_ROOM, it is unpinned.
 */
function usePins(
  box: RefObject<HTMLDivElement | null>,
  scroller: RefObject<HTMLDivElement | null>,
  table: TableData,
  keyPinned: boolean,
  setKeyPinned: (on: boolean) => void,
) {
  useEffect(() => {
    const el = box.current!;
    const view = scroller.current!;
    const heads = [...el.querySelectorAll<HTMLElement>("thead th[data-pin]")];
    const keyHead = el.querySelector<HTMLElement>("thead th[data-key]");
    const width = (h: Element) => h.getBoundingClientRect().width;
    const place = () => {
      let left = 0;
      heads.forEach((h, k) => {
        el.style.setProperty(`--pin-${k}`, `${left}px`);
        left += width(h);
      });
      if (!matchMedia(PHONE).matches) {
        el.style.removeProperty("--room");
        setKeyPinned(true);
        return;
      }
      if (keyHead) setKeyPinned(view.clientWidth - (keyPinned ? left : left + width(keyHead)) - STRIP >= MIN_ROOM);
      el.style.setProperty("--room", `${view.clientWidth - left - STRIP}px`);
    };
    place();
    const sized = new ResizeObserver(place);
    for (const h of [view, ...heads, ...(keyHead ? [keyHead] : [])]) sized.observe(h);
    return () => sized.disconnect();
  }, [box, scroller, table, keyPinned, setKeyPinned]);
}

/**
 * A published table: sortable from its headers, figures right-aligned in tabular figures, the header held in view, a
 * total row held below the rest, and a fade with a button at each side that has columns out of view. A chosen column
 * reads as a narrow column of ticks before the first; the ticks, the row label and the key column stay in view as the
 * rest scroll sideways, at any width.
 */
export function Table({ table, label }: { table: TableData; label?: string }) {
  const t = copy.outputCopy;
  const [sort, setSort] = useState<Sort>(null);
  const [all, setAll] = useState(false);
  const { rows: body, footer } = useMemo(() => footerRows(table), [table]);
  const fits = useMemo(() => columnFits(table.columns, body), [table.columns, body]);
  const rows = useMemo(() => (sort ? sortRows(body, sort.column, sort.dir) : body), [body, sort]);
  const shown = all ? rows : rows.slice(0, FIRST);
  const { ref, more, page } = useOverflow();
  const flip = (column: number) =>
    setSort((now) => (now?.column === column ? { column, dir: now.dir === "asc" ? "desc" : "asc" } : { column, dir: "asc" }));
  const cellClass = (i: number) => (table.columns[i].type === "number" ? "num" : "nowrap" in fits[i] ? s.oneLine : undefined);
  const box = useRef<HTMLDivElement>(null);
  const [keyPinned, setKeyPinned] = useState(true);
  usePins(box, ref, table, keyPinned, setKeyPinned);
  const chosen = table.chosen ? table.columns.findIndex((c) => c.name === table.chosen) : -1;
  const shownColumns = table.columns.map((c, i) => ({ c, i })).filter(({ i }) => i !== chosen);
  const label0 = shownColumns[0]?.i;
  const found = table.key ? table.columns.findIndex((c) => c.name === table.key) : -1;
  const key = found >= 0 && found !== chosen && found !== label0 ? found : -1;
  // the key column is drawn straight after the row label, so the column the question is about is in view at rest;
  // pinning alone keeps a column from scrolling out to the left but cannot bring one in from the right
  const columns = key < 0 ? shownColumns : [shownColumns[0], ...shownColumns.filter(({ i }) => i === key), ...shownColumns.slice(1).filter(({ i }) => i !== key)];
  const pins: (number | "tick")[] = [
    ...(chosen >= 0 ? ["tick" as const] : []),
    ...(label0 === undefined ? [] : [label0]),
    ...(key >= 0 && keyPinned ? [key] : []),
  ];
  const pin = (at: number | "tick", style?: CSSProperties) => {
    const k = pins.indexOf(at);
    const marks = {
      "data-key": at === key ? "" : undefined,
      "data-text": at !== "tick" && table.columns[at].type === "text" ? "" : undefined,
      "data-pin-last": k >= 0 && k === pins.length - 1 ? "" : undefined,
    };
    return k < 0 ? { ...marks, style } : { ...marks, "data-pin": "", style: { ...style, left: `var(--pin-${k})` } };
  };
  const cells = (row: Cell[]) => (
    <>
      {chosen >= 0 ? (
        <td className={s.tick} {...pin("tick")}>
          {row[chosen] === true ? <Check width={14} height={14} /> : null}
          <span className={s.hidden}>{formatCell(row[chosen] === true, table.columns[chosen])}</span>
        </td>
      ) : null}
      {columns.map(({ c, i }) => (
        <td key={i} className={cellClass(i)} {...pin(i)}>
          {formatCell(row[i], c)}
        </td>
      ))}
    </>
  );
  return (
    <>
      <div ref={box} className={s.tableBox} data-overflow={more.left || more.right || undefined}>
        <div ref={ref} className={`table-wrap ${s.tableScroll}`}>
          <table className={`table ${s.table}`} aria-label={label}>
            <thead>
              <tr>
                {chosen >= 0 ? (
                  <th scope="col" className={s.tick} {...pin("tick")}>
                    <span className={s.hidden}>{table.columns[chosen].name}</span>
                  </th>
                ) : null}
                {columns.map(({ c, i }) => {
                  const dir = sort?.column === i ? sort.dir : undefined;
                  const fit = fits[i];
                  return (
                    <th
                      key={i}
                      scope="col"
                      className={c.type === "number" ? "num" : undefined}
                      {...pin(i, "minCh" in fit ? { minWidth: `min(${fit.minCh}ch, var(--room, ${fit.minCh}ch))` } : undefined)}
                      aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : "none"}
                    >
                      <button type="button" className={s.sort} onClick={() => flip(i)}>
                        <span>{c.name}</span>
                        <Chevron className={s.sortMark} data-dir={dir} width={12} height={12} />
                      </button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {shown.map((row, r) => (
                <tr key={r}>{cells(row)}</tr>
              ))}
            </tbody>
            {footer.length ? (
              <tfoot>
                {footer.map((row, r) => (
                  <tr key={r}>{cells(row)}</tr>
                ))}
              </tfoot>
            ) : null}
          </table>
        </div>
        {more.left ? (
          <div className={s.edge} data-side="left">
            <button type="button" className={`btn small ${s.edgeButton}`} aria-label={t.earlierColumns} title={t.earlierColumns} onClick={() => page(-1)}>
              <Chevron width={14} height={14} />
            </button>
          </div>
        ) : null}
        {more.right ? (
          <div className={s.edge} data-side="right">
            <button type="button" className={`btn small ${s.edgeButton}`} aria-label={t.moreColumns} title={t.moreColumns} onClick={() => page(1)}>
              <Chevron width={14} height={14} />
            </button>
          </div>
        ) : null}
      </div>
      {shown.length < rows.length || table.total_rows > table.rows.length ? (
        <div className={`${s.tableFoot} t-small`}>
          {table.total_rows > table.rows.length ? <p>{t.firstRows(table.rows.length, table.total_rows)}</p> : null}
          {shown.length < rows.length ? (
            <button type="button" className="btn small" onClick={() => setAll(true)}>
              {t.showAll(rows.length)}
            </button>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
