"""Helpers inside the workspace: show() turns a chart, map or table into an output file and prints the publish call,
and `python -m workspace extract|preview <file>` reads documents for the host."""
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

OUTPUTS = Path("/workspace/outputs")
MAX_TABLE_ROWS = 5000
TYPES = {".vl.json": "chart", ".plotly.json": "chart", ".geojson": "map", ".table.json": "table", ".csv": "table",
         ".md": "document", ".xlsx": "file", ".pptx": "file", ".docx": "file", ".pdf": "file", ".png": "image",
         ".jpg": "image", ".jpeg": "image", ".svg": "image", ".html": "html"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "output"


def _column(name: str, series) -> dict:
    import pandas as pd

    if pd.api.types.is_bool_dtype(series):
        return {"name": name, "type": "bool"}
    if pd.api.types.is_integer_dtype(series):
        return {"name": name, "type": "number", "format": "integer"}
    if pd.api.types.is_numeric_dtype(series):
        return {"name": name, "type": "number", "format": "decimal", "digits": 2}
    if pd.api.types.is_datetime64_any_dtype(series):
        return {"name": name, "type": "date"}
    return {"name": name, "type": "text", "format": "text"}


def table_json(df, chosen: str | None = None, key: str | None = None) -> dict:
    """The table output format: typed columns, at most MAX_TABLE_ROWS rows, and the chosen and key column names when
    given; publish checks them."""
    import pandas as pd

    if not isinstance(df.index, pd.RangeIndex):
        df = df.reset_index()
    df.columns = [str(c) for c in df.columns]
    head = df.head(MAX_TABLE_ROWS)
    # pandas' JSON writer already turns NaN into null, numpy scalars into numbers and dates into ISO strings.
    rows = json.loads(head.to_json(orient="split", index=False, date_format="iso"))["data"]
    table = {"columns": [_column(c, df[c]) for c in df.columns], "rows": rows, "total_rows": len(df)}
    return table | {k: v for k, v in (("chosen", chosen), ("key", key)) if v is not None}


def _type_of(path: str) -> str:
    name = path.lower()
    for ext, kind in TYPES.items():
        if name.endswith(ext):
            return kind
    raise ValueError(f"{path} has no publishable type; use one of {', '.join(TYPES)}.")


def show(obj, title: str, caption: str = "", name: str | None = None, chosen: str | None = None,
         key: str | None = None) -> str:
    """Write obj to the right file under /workspace/outputs, print the publish call to make, and return the path.

    For a DataFrame, chosen names a true and false column marking the recommended rows and key the column being
    optimised."""
    module = type(obj).__module__
    stem = OUTPUTS / _slug(name or title)
    if isinstance(obj, (str, os.PathLike)):
        path = os.path.abspath(obj)
    elif module.startswith("altair"):
        path = f"{stem}.vl.json"
        Path(path).write_text(obj.to_json())
    elif module.startswith("plotly"):
        path = f"{stem}.plotly.json"
        Path(path).write_text(obj.to_json())
    elif module.startswith("geopandas"):
        path = f"{stem}.geojson"
        Path(path).write_text((obj if obj.crs is None else obj.to_crs(4326)).to_json())
    elif module.startswith(("pandas", "polars")):
        path = f"{stem}.table.json"
        df = obj if module.startswith("pandas") else obj.to_pandas()
        Path(path).write_text(json.dumps(table_json(df, chosen, key)))
    elif module.startswith("matplotlib"):
        path = f"{stem}.png"
        obj.savefig(path, dpi=144, bbox_inches="tight")
    else:
        raise TypeError(f"show() takes an Altair chart, Plotly figure, GeoDataFrame, DataFrame, matplotlib Figure "
                        f"or a file path, not {type(obj).__name__}.")
    args = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}"
                     for k, v in (("path", path), ("type", _type_of(path)), ("title", title), ("caption", caption)))
    print(f"publish({args})")
    return path


def _cell(value) -> str:
    return "" if value is None else str(value)


def extract(path: str) -> dict:
    kind = Path(path).suffix.lower().lstrip(".")
    if kind == "pdf":
        import pdfplumber

        with pdfplumber.open(path) as pdf:
            texts = [page.extract_text() or "" for page in pdf.pages]
        if not any(t.strip() for t in texts):
            return {"kind": "pdf", "text": "", "pages": len(texts),
                    "note": f"This PDF has {len(texts)} pages and no text layer; it may be a scan."}
        text = "\n".join(f"--- page {n} ---\n{t}" for n, t in enumerate(texts, 1))
        return {"kind": "pdf", "text": text, "pages": len(texts)}
    if kind == "docx":
        import docx
        from docx.table import Table

        parts = []
        for block in docx.Document(path).iter_inner_content():
            if isinstance(block, Table):
                parts += ["\t".join(cell.text for cell in row.cells) for row in block.rows]
            else:
                parts.append(block.text)
        return {"kind": "docx", "text": "\n".join(parts)}
    if kind in ("xlsx", "xls"):
        from python_calamine import CalamineWorkbook

        book = CalamineWorkbook.from_path(path)
        parts, sheets = [], []
        for name in book.sheet_names:
            sheet = book.get_sheet_by_name(name)
            sheets.append({"name": name, "rows": sheet.height, "columns": sheet.width})
            parts.append(f"=== {name} ({sheet.height} rows, {sheet.width} columns) ===")
            parts += ["\t".join(_cell(v) for v in row) for row in sheet.to_python(nrows=30)]
        return {"kind": kind, "text": "\n".join(parts), "sheets": sheets}
    raise SystemExit(f"extract reads PDF, DOCX, XLSX and XLS files, not {Path(path).name}.")


def _pdf_pages(pdf: str, outdir: Path) -> dict:
    """The first six pages as page-<n>.png, with how many were drawn and how many the file has."""
    subprocess.run(["pdftoppm", "-png", "-r", "80", "-f", "1", "-l", "6", pdf, str(outdir / "page")], check=True)
    pages = sorted(outdir.glob("page-*.png"))
    for page in pages:  # pdftoppm pads the number to the page count's width
        page.rename(outdir / f"page-{int(page.stem.split('-')[1])}.png")
    info = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True, errors="replace").stdout
    total = next((int(line.split()[1]) for line in info.splitlines() if line.startswith("Pages:")), len(pages))
    return {"pages": len(pages), "total": total}


def _grid(name: str, rows: list[list]) -> dict:
    rows = [row[:30] for row in rows[:201]]
    return {"name": name, "columns": rows[0] if rows else [], "rows": rows[1:]}


def preview(src: str, outdir: str) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    ext = Path(src).suffix.lower()
    if ext == ".pdf":
        return _pdf_pages(src, out)
    if ext in (".pptx", ".docx"):
        with tempfile.TemporaryDirectory() as tmp:
            # A profile per call, because two soffice runs on one profile make the second one fail.
            subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp}/profile", "--headless", "--convert-to",
                            "pdf", "--outdir", tmp, src], check=True, capture_output=True)
            return _pdf_pages(str(Path(tmp) / f"{Path(src).stem}.pdf"), out)
    if ext in (".xlsx", ".xls"):
        from python_calamine import CalamineWorkbook

        book = CalamineWorkbook.from_path(src)
        sheets = []
        for n in book.sheet_names[:3]:
            sheet = book.get_sheet_by_name(n)
            sheets.append({**_grid(n, sheet.to_python(nrows=201)), "sheets_in_book": len(book.sheet_names),
                           "total_rows": max(sheet.height - 1, 0)})  # the first row is the header
    elif ext == ".csv":
        with open(src, newline="", encoding="utf-8-sig", errors="replace") as f:
            sheets = [_grid(Path(src).stem, [row for _, row in zip(range(201), csv.reader(f))])]
    else:
        raise SystemExit(f"preview shows PDF, PPTX, DOCX, XLSX and CSV files, not {Path(src).name}.")
    (out / "sheets.json").write_text(json.dumps(sheets, default=str, ensure_ascii=False))
    return {"sheets": len(sheets)}


def main(argv: list[str]) -> None:
    if len(argv) == 2 and argv[0] == "extract":
        print(json.dumps(extract(argv[1]), ensure_ascii=False))
    elif len(argv) == 3 and argv[0] == "preview":
        print(json.dumps(preview(argv[1], argv[2])))
    else:
        raise SystemExit("usage: python -m workspace extract <file> | preview <file> <outdir>")


if __name__ == "__main__":
    main(sys.argv[1:])
