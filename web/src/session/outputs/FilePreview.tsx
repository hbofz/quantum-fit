import { useEffect, useState } from "react";
import * as copy from "../../copy";
import { bytes } from "../../format";
import type { OutputVersion } from "../types";
import s from "./outputs.module.css";
import { Table } from "./Table";
import { numeric, type Cell, type TableData } from "./table";

/** total_rows, when given, counts every row of the file, not only the rows the preview holds. */
type Sheet = { name: string; columns: Cell[]; rows: Cell[][]; sheets_in_book?: number; total_rows?: number };
type Props = { version: OutputVersion; title: string; mode: "view" | "render"; onReady: () => void };

/** A deck's first pages, three across and two down, when the output is shown in a single view. */
const CONTACT = 6;

/** A sheet's preview grid as a table: a column is a number column when every filled cell in it is or reads as a number. */
export function sheetTable(sheet: Sheet): TableData {
  const width = Math.max(sheet.columns.length, ...sheet.rows.map((r) => r.length));
  const columns = Array.from({ length: width }, (_, i) => {
    const filled = sheet.rows.map((r) => r[i]).filter((v) => v !== null && v !== undefined && v !== "");
    const name = sheet.columns[i] === null || sheet.columns[i] === undefined || sheet.columns[i] === "" ? `Column ${i + 1}` : String(sheet.columns[i]);
    return { name, type: filled.length && filled.every((v) => numeric(v) !== undefined) ? ("number" as const) : ("text" as const) };
  });
  return { columns, rows: sheet.rows.map((r) => Array.from({ length: width }, (_, i) => r[i] ?? null)), total_rows: sheet.total_rows ?? sheet.rows.length };
}

/** The line above a workbook's sheet tabs when the preview holds fewer sheets than the workbook. */
export function moreSheets(sheets: Sheet[]): string | undefined {
  const total = sheets[0]?.sheets_in_book;
  return total !== undefined && total > sheets.length ? copy.outputCopy.moreSheets(sheets.length, total) : undefined;
}

/** The line under a file's pages when the preview holds only its first pages. */
export function morePages(shown: number, total: number | undefined): string | undefined {
  return total !== undefined && total > shown ? copy.outputCopy.morePages(shown, total) : undefined;
}

/** A published file: its download, and its pages as images or its sheets as tables when a preview was made. */
export function FilePreview({ version, title, mode, onReady }: Props) {
  const t = copy.outputCopy;
  const kind = version.format.toUpperCase();
  const all = version.previews?.pages ?? [];
  const contact = mode === "render" && version.format === "pptx";
  const pages = contact ? all.slice(0, CONTACT) : all;
  const [sheets, setSheets] = useState<Sheet[] | null>(null);
  const [sheet, setSheet] = useState(0);
  const sheetsUrl = version.previews?.sheets;
  const textUrl = version.previews?.text;
  const totalPages = version.previews?.total_pages ?? all.length;
  // null while it loads, false when it could not be read
  const [text, setText] = useState<string | false | null>(null);

  useEffect(() => {
    if (!sheetsUrl) return;
    fetch(sheetsUrl)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.statusText))))
      .then((found: Sheet[]) => setSheets(Array.isArray(found) ? found : []))
      .catch(() => setSheets([]));
  }, [sheetsUrl]);

  useEffect(() => {
    if (!textUrl) return;
    fetch(textUrl)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(r.statusText))))
      .then(setText)
      .catch(() => setText(false));
  }, [textUrl]);

  useEffect(() => {
    if (!pages.length && (!sheetsUrl || sheets) && (!textUrl || text !== null)) onReady();
  }, [sheets, text]);

  const head = (
    <div className={`${s.fileHead} t-small`}>
      <span className="num">
        {kind}, {bytes(version.bytes)}
      </span>
      <a className="btn small" href={version.downloadUrl} download>
        {t.download} {kind}
      </a>
    </div>
  );

  let body = null;
  if (pages.length)
    body = (
      <div className={contact ? s.contact : s.pages}>
        {pages.map((src, i) => (
          <figure key={src}>
            <img
              className={s.pageImage}
              src={src}
              alt={`${title}, ${t.page(i + 1, totalPages).toLowerCase()}`}
              loading="lazy"
              // pages load lazily, so a long document's last pages may never load unseen: the first one drawn is ready
              onLoad={i ? undefined : onReady}
              onError={i ? undefined : onReady}
            />
            {contact ? null : <figcaption className="t-caption num">{t.page(i + 1, totalPages)}</figcaption>}
          </figure>
        ))}
        {contact ? null : morePages(all.length, version.previews?.total_pages) ? (
          <p className={`${s.pagesNote} t-small`}>{morePages(all.length, version.previews?.total_pages)}</p>
        ) : null}
      </div>
    );
  else if (sheets?.length) {
    const more = moreSheets(sheets);
    body = (
      <div className={s.sheets}>
        {more ? <p className={`${s.sheetsNote} t-caption`}>{more}</p> : null}
        {sheets.length > 1 ? (
          <div className="tabs" role="tablist" aria-label={t.sheets}>
            {sheets.map((sh, i) => (
              <button key={i} type="button" role="tab" aria-selected={i === sheet} onClick={() => setSheet(i)}>
                {sh.name}
              </button>
            ))}
          </div>
        ) : null}
        <Table key={sheet} table={sheetTable(sheets[sheet])} label={sheets[sheet].name} />
      </div>
    );
  } else if (textUrl && typeof text === "string")
    body = (
      <div className={s.textFile}>
        {version.previews?.cut ? <p className={`${s.sheetsNote} t-caption`}>{t.firstText}</p> : null}
        <pre className={s.textBody}>{text}</pre>
      </div>
    );
  else if ((!sheetsUrl || sheets) && (!textUrl || text === false)) body = <p className={`${s.problem} t-small`}>{t.noPreview}</p>;

  return (
    <div className={s.file}>
      {head}
      {body}
    </div>
  );
}
