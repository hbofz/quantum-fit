"""Publishing workspace outputs into a versioned artifact store, and recording the quantum fit verdict."""
import asyncio
import base64
import csv
import dataclasses
import hashlib
import io
import itertools
import json
import os
import posixpath
import re
import shutil
import tempfile
import threading
import traceback
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from qfit.agent.computer import _schema
from qfit.agent.container import Workspace, area_of, confined_open, to_container
from qfit.agent.events import ORCHESTRATOR, AgentEvent
from qfit.agent.errors import ToolError

TYPES = ("chart", "map", "table", "document", "file", "image", "html")
MB = 1 << 20
MAX_BYTES = {"chart": 2 * MB, "map": 10 * MB, "table": 5 * MB, "document": MB, "file": 25 * MB, "image": 10 * MB,
             "html": 5 * MB}
TABLE_ROW_CAP = 5000
FILE_TYPES = (".xlsx", ".pptx", ".docx", ".pdf", ".csv")
FIT_VERDICTS = ("fits", "partly_fits", "does_not_fit")
MAX_FEATURES = 20_000
GEOMETRIES = ("Point", "LineString", "Polygon", "MultiPoint", "MultiLineString", "MultiPolygon")
STYLE_FIELDS = ("color_by", "size_by", "label", "highlight", "rule")
COLUMN_TYPES = ("number", "text", "date", "bool")
VEGA_KEYS = ("mark", "layer", "concat", "hconcat", "vconcat", "facet", "repeat")
MEDIA_TYPES = {"json": "application/json", "geojson": "application/geo+json", "md": "text/markdown; charset=utf-8",
               "html": "text/html; charset=utf-8", "png": "image/png", "jpg": "image/jpeg",
               "svg": "image/svg+xml; charset=utf-8", "pdf": "application/pdf", "csv": "text/csv; charset=utf-8",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
PREVIEW_TIMEOUT_S = 120
MAX_PREVIEW_BYTES = 10 * MB
MAX_PREVIEW_PAGES = 6  # workspace.py renders at most the first six pages
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
INPUT_PREVIEWS = "input-previews"  # under the session folder, outside the workspace the agent can write
INPUT_PARTS = re.compile(r"page-[1-6]\.png|sheets\.json|text\.txt")
MAX_INPUT_BYTES = 25 * MB
SHEET_ROWS, SHEET_COLUMNS = 200, 30  # as workspace.py's _grid
TEXT_PREVIEW_CHARS = 200_000
MAX_INDENTED_JSON = 5 * MB


def decode_csv(raw: bytes, default_sep: str = ",") -> tuple[str, str, str]:
    """A delimited text file's text, encoding (UTF-8, else Latin-1) and sniffed delimiter."""
    try:
        text, encoding = raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        text, encoding = raw.decode("latin-1"), "latin-1"
    try:
        sep = csv.Sniffer().sniff(text[:65536], delimiters=",;\t|").delimiter
    except csv.Error:  # a single column, or too few rows to tell
        sep = default_sep
    return text, encoding, sep


@dataclass
class Artifact:
    id: str
    title: str
    type: str
    format: str
    caption: str
    version: int
    sha256: str
    name: str  # the stored file, <sha256>.<ext>
    source: str  # the /workspace/outputs path it was published from
    bytes: int
    media_type: str
    at: float
    previews: dict | None  # {"pages": n}, {"sheets": True} or None
    change: str = ""  # what is new in this version; last, so lines written before it existed still load

    def to_json(self) -> dict:
        return dataclasses.asdict(self)


class ArtifactStore:
    """Published files under their content hash, and one appended JSON line per published version."""

    def __init__(self, dir: Path, url_base: str):
        self.dir = Path(dir)
        self.url_base = url_base
        self.dir.mkdir(parents=True, exist_ok=True)
        self._log = self.dir / "artifacts.jsonl"
        self._lock = threading.Lock()

    def records(self) -> list[Artifact]:
        try:
            lines = self._log.read_text().splitlines()
        except FileNotFoundError:
            return []
        found = []
        for line in lines:
            try:
                found.append(Artifact(**json.loads(line)))
            except (ValueError, TypeError):  # a line torn by a crash mid-write
                pass
        return found

    def get(self, id: str) -> Artifact | None:
        return next((a for a in self.records() if a.id == id), None)

    def add(self, title: str, type: str, format: str, caption: str, data: bytes, ext: str, source: str,
            previews: dict | None, change: str = "") -> Artifact:
        sha = hashlib.sha256(data).hexdigest()
        with self._lock:
            earlier = self.records()
            a = Artifact(f"a{len(earlier) + 1}", title, type, format, caption,
                         sum(r.title == title for r in earlier) + 1, sha, f"{sha}.{ext}", source, len(data),
                         MEDIA_TYPES[ext], time.time(), previews, change)
            path = self.path(a)
            if not path.exists():
                path.write_bytes(data)
            with self._log.open("a") as f:
                if f.tell() and not self._log.read_bytes().endswith(b"\n"):
                    f.write("\n")  # end a torn line so this record stays readable
                f.write(json.dumps(a.to_json()) + "\n")
        return a

    def path(self, a: Artifact) -> Path:
        return self.dir / a.name

    def page_path(self, a: Artifact, n: int) -> Path:
        return self.dir / f"{a.id}-page-{n}.png"

    def sheets_path(self, a: Artifact) -> Path:
        return self.dir / f"{a.id}-sheets.json"

    def event_data(self, a: Artifact) -> dict:
        data = a.to_json()
        del data["sha256"], data["name"]
        url = f"{self.url_base}/{a.id}"
        data |= {"url": url, "download_url": f"{url}?download=1"}
        if a.previews and a.previews.get("pages"):
            data["previews"] = {"pages": [f"{url}/pages/{n}" for n in range(1, a.previews["pages"] + 1)]}
            if a.previews.get("total"):
                data["previews"]["total_pages"] = a.previews["total"]
        elif a.previews and a.previews.get("sheets"):
            data["previews"] = {"sheets": f"{url}/sheets"}
        return data


def _no_constant(name: str):
    raise ToolError(f"JSON outputs cannot hold {name}, which browsers cannot read; write null for a missing value.")


def _json(data: bytes, what: str):
    try:
        return json.loads(data, parse_constant=_no_constant)
    except (ValueError, UnicodeDecodeError) as e:
        raise ToolError(f"This {what} is not valid JSON: {e}.") from None


def _text(data: bytes, what: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{what} must be UTF-8 text; save it with encoding='utf-8'.") from None


def _loads_url(node) -> bool:
    """Whether any data object, or any entry of a data list, anywhere in a spec names a URL."""
    if isinstance(node, list):
        return any(_loads_url(x) for x in node)
    if not isinstance(node, dict):
        return False
    data = node.get("data")
    if any(isinstance(d, dict) and "url" in d for d in (data if isinstance(data, list) else [data])):
        return True
    return any(_loads_url(v) for v in node.values())


def _chart(data: bytes) -> str:
    spec = _json(data, "chart")
    schema = str(spec.get("$schema", "")) if isinstance(spec, dict) else ""
    if "vega" in schema and "vega-lite" not in schema:  # vega-embed would run it as full Vega, which can fetch URLs
        raise ToolError("This is neither a Vega-Lite spec nor a Plotly figure.")
    if isinstance(spec, dict) and ("vega-lite" in schema or any(k in spec for k in VEGA_KEYS)):
        if _loads_url(spec):
            raise ToolError("Charts must carry their data inline as values; this one loads data from a URL.")
        return "vega-lite"
    if isinstance(spec, dict) and isinstance(spec.get("data"), list) and all(isinstance(t, dict) for t in spec["data"]):
        return "plotly"
    raise ToolError("This is neither a Vega-Lite spec nor a Plotly figure.")


def _positions(coords):
    """Every [x, y, ...] position in a GeoJSON coordinates array, at any nesting depth."""
    if isinstance(coords, list) and coords and all(isinstance(c, (int, float)) for c in coords):
        yield coords
    elif isinstance(coords, list):
        for c in coords:
            yield from _positions(c)


def _map(data: bytes) -> None:
    fc = _json(data, "map")
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list):
        raise ToolError("A map must be a GeoJSON FeatureCollection.")
    features = fc["features"]
    if len(features) > MAX_FEATURES:
        raise ToolError(f"A map can hold at most {MAX_FEATURES:,} features; this one has {len(features):,}.")
    names = set()
    for n, f in enumerate(features, 1):
        geometry = f.get("geometry") if isinstance(f, dict) else None
        if not isinstance(f, dict) or f.get("type") != "Feature":
            raise ToolError(f"Feature {n} is not a GeoJSON Feature.")
        if geometry is None:  # GeoJSON allows a feature without a location
            continue
        if not isinstance(geometry, dict) or geometry.get("type") not in GEOMETRIES:
            raise ToolError(f"Feature {n} has no Point, LineString or Polygon geometry (or a Multi form of one).")
        positions = list(_positions(geometry.get("coordinates")))
        if not positions or any(len(p) < 2 for p in positions):
            raise ToolError(f"Feature {n} has no usable coordinates.")
        for p in positions:
            if not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90):
                raise ToolError(f"These coordinates are not longitude and latitude in EPSG:4326 (one is {p[0]}, "
                                f"{p[1]}); reproject with to_crs(4326).")
        names |= set(f.get("properties") or {})
    style = fc.get("style")
    if style is None:
        return
    if not isinstance(style, dict) or not set(style) <= {*STYLE_FIELDS, "tooltip"}:
        raise ToolError("The map style may only hold color_by, size_by, label, highlight, rule and tooltip.")
    tooltip = style.get("tooltip", [])
    named = [style[k] for k in STYLE_FIELDS if k in style] + (tooltip if isinstance(tooltip, list) else [None])
    if not all(isinstance(name, str) for name in named):
        raise ToolError("color_by, size_by, label, highlight and rule name one property each, and tooltip is a list "
                        "of property names.")
    for name in named:
        if name not in names:
            raise ToolError(f'The map style names the property "{name}", which no feature has.')


def _check_table(table) -> dict:
    ok = (isinstance(table, dict) and isinstance(table.get("columns"), list) and isinstance(table.get("rows"), list)
          and isinstance(table.get("total_rows"), int)
          and all(isinstance(c, dict) and isinstance(c.get("name"), str) and c.get("type") in COLUMN_TYPES
                  for c in table["columns"]))
    if not ok:
        raise ToolError('A table needs "columns" (each with a name and a type of number, text, date or bool), "rows" '
                        'and "total_rows"; show(df) writes one.')
    width = len(table["columns"])
    if not all(isinstance(r, list) and len(r) == width for r in table["rows"]):
        raise ToolError(f"Every table row must be a list of {width} values, one per column.")
    footer = table.get("footer", [])
    if not (isinstance(footer, list) and all(isinstance(r, list) and len(r) == width for r in footer)):
        raise ToolError(f"A table footer must be a list of rows of {width} values, such as a total row.")
    names = [c["name"] for c in table["columns"]]
    for i, c in enumerate(table["columns"]):
        if c["type"] == "number" and is_identifier(c["name"]):  # show() types a numeric ZIP as a number
            table["columns"][i] = {"name": c["name"], "type": "text", "format": "text"}
            for r in table["rows"] + footer:
                r[i] = _id_text(r[i])
    chosen, key = table.get("chosen"), table.get("key")
    if chosen is not None and (chosen not in names or table["columns"][names.index(chosen)]["type"] != "bool"):
        raise ToolError(f'The table\'s "chosen" names a column of true and false values; "{chosen}" is not one.')
    if key is not None and key not in names:
        raise ToolError(f'The table\'s "key" names one of its columns; there is no column "{key}".')
    table["total_rows"] = max(table["total_rows"], len(table["rows"]))
    table["rows"] = table["rows"][:TABLE_ROW_CAP]
    return table


def is_identifier(name: str) -> bool:
    """Whether a column name says it holds codes, such as a ZIP or a store id, that read as text and not amounts."""
    # The word ends the name, so a ZIP or store id matches and an amount such as zip_population does not.
    return re.search(r"(?i)(?:^|[^a-z])(?:id|zip|zipcode|postcode|postal|fips)(?:[ _-]?code)?$",
                     name.strip()) is not None


def _id_text(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return value if value is None else str(value)


def _column(name: str, series: pd.Series) -> dict:
    """The column types show() gives a DataFrame, as _column in docker/workspace/workspace.py does, with identifiers
    kept as text."""
    if is_identifier(name):
        return {"name": name, "type": "text", "format": "text"}
    if pd.api.types.is_bool_dtype(series):
        return {"name": name, "type": "bool"}
    if pd.api.types.is_integer_dtype(series):
        return {"name": name, "type": "number", "format": "integer"}
    if pd.api.types.is_numeric_dtype(series):
        return {"name": name, "type": "number", "format": "decimal", "digits": 2}
    if pd.api.types.is_datetime64_any_dtype(series):
        return {"name": name, "type": "date"}
    return {"name": name, "type": "text", "format": "text"}


def _csv_table(data: bytes) -> dict:
    text, _, sep = decode_csv(data)
    try:
        header = pd.read_csv(io.StringIO(text), sep=sep, nrows=0).columns
        df = pd.read_csv(io.StringIO(text), sep=sep, dtype={c: str for c in header if is_identifier(str(c))})
    except Exception as e:
        raise ToolError(f"This CSV could not be read: {e}") from None
    df.columns = [str(c) for c in df.columns]
    for c in df.columns:
        if df[c].dtype == object and not is_identifier(c):
            try:
                df[c] = pd.to_datetime(df[c], format="ISO8601")
            except (ValueError, TypeError):
                pass
    head = df.head(TABLE_ROW_CAP)
    rows = json.loads(head.to_json(orient="split", index=False, date_format="iso"))["data"]
    return {"columns": [_column(c, df[c]) for c in df.columns], "rows": rows, "total_rows": len(df)}


def _image(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"<svg", b"<?xml")):
        return "svg"
    raise ToolError("Images must be PNG, JPEG or SVG.")


def validate(type: str, name: str, data: bytes) -> tuple[str, bytes, str, str]:
    """Check a file against its output type and return (format, data, media_type, ext)."""
    if type not in TYPES:
        raise ToolError(f"type must be one of {', '.join(TYPES)}.")
    if len(data) > MAX_BYTES[type]:
        raise ToolError(f"A {type} output can be at most {MAX_BYTES[type] // MB} MB; this file is "
                        f"{len(data) / MB:.1f} MB.")
    if type == "chart":
        fmt, ext = _chart(data), "json"
    elif type == "map":
        _map(data)
        fmt, ext = "geojson", "geojson"
    elif type == "table":
        table = _csv_table(data) if name.lower().endswith(".csv") else _check_table(_json(data, "table"))
        fmt, ext, data = "table", "json", json.dumps(table, ensure_ascii=False).encode()
    elif type == "document":
        _text(data, "A document")
        fmt, ext = "markdown", "md"
    elif type == "file":
        ext = posixpath.splitext(name)[1].lower()
        if ext not in FILE_TYPES:
            raise ToolError(f"A file output must be one of {', '.join(FILE_TYPES)}.")
        fmt = ext = ext[1:]
    elif type == "image":
        fmt = _image(data)
        ext = {"jpeg": "jpg"}.get(fmt, fmt)
    else:
        _text(data, "An html output")
        fmt, ext = "html", "html"
    return fmt, data, MEDIA_TYPES[ext], ext


Render = Callable[[Artifact], Awaitable[bytes | str]]


def _read_output(ws: Workspace, path: str, type: str) -> tuple[str, bytes, str, str]:
    if type not in TYPES:
        raise ToolError(f"type must be one of {', '.join(TYPES)}.")
    raw = confined_open(ws.root, posixpath.relpath(path, "/workspace"), MAX_BYTES[type])
    return validate(type, posixpath.basename(path), raw)


def _previews(ws: Workspace, path: str, sha: str) -> tuple[dict | None, dict[str, bytes]]:
    """Render a file's pages or sheets in the workspace and read them back, as (previews, files by kind).

    Anything in the workspace may have been changed by the agent, so the counts and files are checked."""
    folder = f".previews/{sha[:12]}"
    # -P keeps a workspace.py in the working folder from standing in for the real module.
    result = ws.exec(["python", "-P", "-m", "workspace", "preview", path, f"/workspace/{folder}"],
                     timeout_s=PREVIEW_TIMEOUT_S)
    if result.timed_out:
        raise ToolError(f"it took longer than {PREVIEW_TIMEOUT_S} seconds")
    if result.exit_code != 0:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        raise ToolError(lines[-1] if lines else "the converter stopped")
    found = json.loads(result.stdout)
    pages = found.get("pages") if isinstance(found, dict) else None
    if type(pages) is int and 1 <= pages <= MAX_PREVIEW_PAGES:
        files = {f"page-{n}": confined_open(ws.root, f"{folder}/page-{n}.png", MAX_PREVIEW_BYTES)
                 for n in range(1, pages + 1)}
        if not all(blob.startswith(PNG_MAGIC) for blob in files.values()):
            raise ToolError("a page image is not a PNG")
        total = found.get("total")
        return ({"pages": pages, "total": total} if type(total) is int and total >= pages else {"pages": pages}), files
    if isinstance(found, dict) and found.get("sheets"):
        sheets = confined_open(ws.root, f"{folder}/sheets.json", MAX_PREVIEW_BYTES)
        if not isinstance(json.loads(sheets), list):
            raise ToolError("the sheet preview is not a list of sheets")
        return {"sheets": True}, {"sheets": sheets}
    raise ToolError("it has nothing to show")


def _host_preview(name: str, data: bytes) -> tuple[dict, dict[str, bytes]] | None:
    """A CSV or TSV as one sheet and a TXT or JSON file as text, read here since the standard library parses them
    safely; None for the formats the workspace converter reads."""
    stem, ext = posixpath.splitext(name)
    ext = ext.lower()
    if ext in (".csv", ".tsv"):
        rows = csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"), newline=""),
                          delimiter="\t" if ext == ".tsv" else ",")
        head = [row[:SHEET_COLUMNS] for row in itertools.islice(rows, SHEET_ROWS + 1)]
        total = max(len(head) - 1, 0) + sum(1 for _ in rows)
        sheet = {"name": stem, "columns": head[0] if head else [], "rows": head[1:], "total_rows": total}
        return {"sheets": True}, {"sheets.json": json.dumps([sheet], ensure_ascii=False).encode()}
    if ext in (".txt", ".json"):
        text = data.decode("utf-8-sig", errors="replace")
        if ext == ".json" and len(data) <= MAX_INDENTED_JSON:
            try:
                text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            except ValueError:  # shown as it is
                pass
        return ({"text": True, "cut": len(text) > TEXT_PREVIEW_CHARS},
                {"text.txt": text[:TEXT_PREVIEW_CHARS].encode()})
    return None


_making: dict[Path, threading.Lock] = {}  # One small lock per file content ever previewed, never freed
_making_guard = threading.Lock()


def make_input_preview(session_dir: Path, name: str, ws: Workspace | None) -> dict | None:
    """The preview of the person's file inputs/<name>, made once per content and kept under
    <session_dir>/input-previews/<key>/, outside the workspace. A CSV, TSV, TXT or JSON preview is read here from the
    read-only inputs; a PDF, DOCX or XLSX one comes from the workspace converter, with the checks published files get.

    One call at a time makes a given content's preview, and the others wait for it. Without a workspace only the
    formats read here are made. A converter failure is not kept, so the next open tries again; a format read here
    that cannot be read is kept as previews None. Raises ToolError when there is no such input."""
    if "/" in name or name.startswith("."):
        raise ToolError("That path is not allowed.")
    data = confined_open(Path(session_dir) / "workspace", f"inputs/{name}", MAX_INPUT_BYTES)
    sha = hashlib.sha256(data).hexdigest()
    folder = Path(session_dir) / INPUT_PREVIEWS / sha[:12]
    with _making_guard:
        lock = _making.setdefault(folder, threading.Lock())
    with lock:
        try:
            return json.loads((folder / "meta.json").read_text())
        except (OSError, ValueError):
            pass
        meta = {"key": sha[:12], "format": posixpath.splitext(name)[1].lower().lstrip("."), "bytes": len(data),
                "previews": None}
        try:
            made = _host_preview(name, data)
        except Exception:  # csv.Error for a field past the module's limit, or anything else odd in the file
            made = None
            traceback.print_exc()
        if made is None and posixpath.splitext(name)[1].lower() not in (".csv", ".tsv", ".txt", ".json"):
            if ws is None:
                return meta
            try:
                previews, files = _previews(ws, f"/workspace/inputs/{name}", sha)
            except Exception as e:  # a timeout or a container that would not start may pass, so nothing is kept
                print(f"No preview of {name}: {e}")
                return meta
            made = previews, {f"{kind}.png" if kind.startswith("page-") else "sheets.json": blob
                              for kind, blob in files.items()}
        files = {}
        if made is not None:
            meta["previews"], files = made
        folder.parent.mkdir(exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=folder.parent))
        try:
            for part, blob in files.items():
                (tmp / part).write_bytes(blob)
            (tmp / "meta.json").write_text(json.dumps(meta))
            os.rename(tmp, folder)
        except OSError:  # kept already, by a server whose lock this one does not share
            shutil.rmtree(tmp, ignore_errors=True)
        return meta


async def publish(ws: Workspace, store: ArtifactStore, emit: Callable[[AgentEvent], None], path: str, type: str,
                  title: str, caption: str = "", change: str = "", render: Render | None = None) -> list[dict]:
    if not title.strip():
        raise ToolError("Give the output a title; publishing the same title again makes a new version.")
    path = to_container(path)
    if area_of(path) != "outputs":
        raise ToolError("Publish files from /workspace/outputs; move it there first.")
    fmt, data, _, ext = await asyncio.to_thread(_read_output, ws, path, type)
    previews, files, notes = None, {}, []
    if type == "file":
        try:
            previews, files = await asyncio.to_thread(_previews, ws, path, hashlib.sha256(data).hexdigest())
        except Exception as e:  # a preview is a nicety and never stops the publish
            notes.append(f"No preview could be made of this file ({str(e) or e.__class__.__name__}); it is published "
                         "without one.")
    a = store.add(title, type, fmt, caption, data, ext, path, previews, str(change or "").strip())
    for kind, blob in files.items():
        target = store.sheets_path(a) if kind == "sheets" else store.page_path(a, int(kind.split("-")[1]))
        target.write_bytes(blob)
    event = store.event_data(a)
    emit(AgentEvent("output", time.time(), ORCHESTRATOR, event))
    summary = {"published": a.id, "title": a.title, "version": a.version, "url": event["url"]}
    blocks = [{"type": "text", "text": json.dumps(summary)}] + [{"type": "text", "text": n} for n in notes]
    if render is not None:
        try:
            shot = await render(a)
        except Exception as e:  # a failed render never takes back a publish that already happened
            shot = str(e) or e.__class__.__name__
        if isinstance(shot, bytes):
            blocks += [{"type": "text", "text": "This is the output as the viewer sees it. Check it before you "
                                                "describe it."},
                       {"type": "image", "data": base64.b64encode(shot).decode(), "mimeType": "image/png"}]
        else:
            blocks.append({"type": "text", "text": f"The rendered view could not be captured: {shot}"})
    return blocks


def record_fit(emit: Callable[[AgentEvent], None], verdict: str, core: str, reasons: list[str], sentence: str) -> dict:
    if verdict not in FIT_VERDICTS:
        raise ToolError("verdict must be fits, partly_fits or does_not_fit.")
    if not sentence.strip():
        raise ToolError("Give the plain sentence that states the verdict for the person.")
    emit(AgentEvent("fit", time.time(), ORCHESTRATOR,
                    {"verdict": verdict, "core": core, "reasons": reasons, "sentence": sentence}))
    return {"recorded": verdict}


SCHEMAS = {
    "publish": _schema({
        "path": {"type": "string", "description": "The file under /workspace/outputs to publish."},
        "type": {"type": "string", "enum": list(TYPES), "description": "What kind of output the file is."},
        "title": {"type": "string", "description": "A short title the person sees; the same title makes a new "
                                                   "version."},
        "caption": {"type": "string", "description": "One or two sentences on what the output shows."},
        "change": {"type": "string", "description": "When you publish a title again, one sentence on what is new in "
                                                    "this version, such as \"Adds Leamington Ramp and moves the "
                                                    "downtown edge out to I-35W.\""}},
        ["path", "type", "title"]),
    "record_fit": _schema({
        "verdict": {"type": "string", "enum": list(FIT_VERDICTS)},
        "core": {"type": "string", "description": "The part of the problem a neutral-atom machine could solve, in "
                                                  "business terms, or empty when nothing fits."},
        "reasons": {"type": "array", "items": {"type": "string"},
                    "description": "The reasons for the verdict, one short sentence each."},
        "sentence": {"type": "string", "description": "The plain sentence that states the verdict for the person."}},
        ["verdict", "core", "reasons", "sentence"]),
}

DESCRIPTIONS = {
    "publish": ("Show a file from /workspace/outputs to the person in the workspace. The seven types and the file "
                "each expects: chart (a Vega-Lite spec with its data inline as values, or a Plotly figure, as JSON; "
                "a colour may be named signal for the answer, grey for the rest, or quantum and classical to tell "
                "those results apart), map (a GeoJSON FeatureCollection in longitude and latitude, EPSG:4326, with "
                "an optional top-level style object holding color_by, size_by, label, highlight, rule and tooltip "
                "property names; highlight names a property that is true on the features to emphasise, such as the "
                "chosen sites, whose names are then always shown; rule names a property that is true, or a short "
                "legend text, on the shapes that draw a rule, such as a circle of half the minimum distance round "
                "each chosen site, drawn as dashed outlines with no fill; a feature may also carry ruled_out_by, the "
                "chosen item that rules it out, and distance_km, both shown on hover), table (table JSON or a CSV; "
                "at most 5000 rows are shown; a last row whose first cell is Total, or the rows of an optional "
                "\"footer\" list in table JSON, stay below the others when the table is sorted; table JSON may name "
                "a \"chosen\" column of true and false values, anywhere in the table, that marks the recommended "
                "rows, and a \"key\" column, the one being optimised, kept in view on a phone), document (UTF-8 "
                "Markdown), file (.xlsx, .pptx, .docx, .pdf or .csv, offered for download with a preview), image "
                "(PNG, JPEG or SVG) and html (a self-contained page with no network access). In Python, `from "
                "workspace import show` and `show(obj, title)` writes the right file for an Altair chart, Plotly "
                "figure, GeoDataFrame, DataFrame or matplotlib figure and prints the publish call to make; for a "
                "DataFrame, show(df, title, chosen=..., key=...) names those columns. Publishing the same title "
                "again makes a new version of that output; give it a change, one sentence on what is new. The result "
                "includes a picture of the output as the person sees it; look at it and publish again if anything is "
                "wrong."),
    "record_fit": ("Record the quantum fit verdict for the problem: fits, partly_fits or does_not_fit, the core a "
                   "neutral-atom machine could solve, the reasons, and the plain sentence the person reads. The "
                   "person sees it beside the results."),
}
