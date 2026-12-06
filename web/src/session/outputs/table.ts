// Table JSON as the workspace writes it, and how its cells sort and read.

export type Column = {
  name: string;
  type: "number" | "text" | "date" | "bool";
  format?: "integer" | "decimal" | "percent" | "text";
  digits?: number;
  unit?: string;
};
export type Cell = string | number | boolean | null;
/** footer holds rows such as a total, which stay below the others whatever the sort. */
export type TableData = { columns: Column[]; rows: Cell[][]; total_rows: number; footer?: Cell[][]; chosen?: string; key?: string };

const UNIT = " ";
const collator = new Intl.Collator("en-GB", { numeric: true, sensitivity: "base" });
const integer = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const decimals = new Map<number, Intl.NumberFormat>();
const percents = new Map<number, Intl.NumberFormat>();
const decimal = (digits: number) =>
  decimals.get(digits) ?? decimals.set(digits, new Intl.NumberFormat("en-GB", { minimumFractionDigits: 0, maximumFractionDigits: digits })).get(digits)!;
const percent = (digits: number) =>
  percents.get(digits) ?? percents.set(digits, new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: digits })).get(digits)!;
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const dayTime = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC" });

const missing = (v: unknown) => v === null || v === undefined || v === "";

const NUMERIC = /^-?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;

/** A cell's value as a number when it is one or is written as one ("52.48", "-1.9"); otherwise undefined. */
export function numeric(v: unknown): number | undefined {
  if (typeof v === "number") return v;
  return typeof v === "string" && NUMERIC.test(v.trim()) ? Number(v) : undefined;
}

/** The rows ordered by one column, as a new list: numbers by value, text in reading order, empty cells last either way. */
export function sortRows<T extends unknown[]>(rows: T[], column: number, dir: "asc" | "desc"): T[] {
  const sign = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const x = a[column];
    const y = b[column];
    if (missing(x) || missing(y)) return Number(missing(x)) - Number(missing(y));
    const nx = numeric(x);
    const ny = numeric(y);
    if (nx !== undefined && ny !== undefined) return sign * (nx - ny);
    return sign * collator.compare(String(x), String(y));
  });
}

/** A dated cell as "12 Nov 2026", with the time when it has one ("12 Nov 2026, 14:02"). */
function formatDate(value: string | number) {
  const d = new Date(typeof value === "string" && /^\d{4}-\d{2}-\d{2}T[^Z+]*$/.test(value) ? `${value}Z` : value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.getUTCHours() || d.getUTCMinutes() ? dayTime.format(d) : day.format(d);
}

/**
 * One cell as it reads in the table: whole numbers with separators, decimals with no trailing zeros, percentages, dates
 * and text.
 */
export function formatCell(value: Cell | undefined, column: Column): string {
  if (missing(value)) return "";
  let text: string;
  if (typeof value === "number" && column.type === "number") {
    if (column.format === "integer") text = integer.format(value);
    else if (column.format === "percent") text = percent(column.digits ?? 1).format(value);
    else if (column.format === "decimal") text = decimal(column.digits ?? 2).format(value);
    else text = Number.isInteger(value) ? integer.format(value) : decimal(column.digits ?? 2).format(value);
  } else if (column.type === "bool" && typeof value === "boolean") text = value ? "Yes" : "No";
  else if (column.type === "date" && typeof value !== "boolean") text = formatDate(value!);
  else text = String(value);
  return column.unit ? `${text}${UNIT}${column.unit}` : text;
}

const TOTAL = /^\s*(grand\s+)?totals?\s*$/i;

/** The body rows and the footer: the table's own footer, else a last row whose first cell reads Total. */
export function footerRows(table: TableData): { rows: Cell[][]; footer: Cell[][] } {
  if (table.footer?.length) return { rows: table.rows, footer: table.footer };
  const last = table.rows.at(-1);
  if (table.rows.length > 1 && typeof last?.[0] === "string" && TOTAL.test(last[0])) return { rows: table.rows.slice(0, -1), footer: [last] };
  return { rows: table.rows, footer: [] };
}

/** Text this long or shorter stays on one line; longer text wraps from a column of WRAP_CH characters. */
const ONE_LINE_CH = 48;
const WRAP_CH = 28;
const SAMPLED = 500;

/** How each column is laid out: figures, dates and short text on one line, long text wrapping at a readable width. */
export function columnFits(columns: Column[], rows: Cell[][]): ({ nowrap: true } | { minCh: number })[] {
  return columns.map((c, i) => {
    if (c.type !== "text") return { nowrap: true };
    const longest = Math.max(0, ...rows.slice(0, SAMPLED).map((r) => formatCell(r[i], c).length));
    return longest <= ONE_LINE_CH ? { nowrap: true } : { minCh: WRAP_CH };
  });
}
