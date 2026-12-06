import base64
import hashlib
import io
import json
import shutil
import subprocess
import time
import uuid

import pytest
from PIL import Image

from qfit.agent import container, outputs
from qfit.agent.container import ExecResult, Workspace
from qfit.agent.outputs import MB, ArtifactStore, is_identifier, publish, record_fit, validate
from qfit.agent.errors import ToolError

DOCKER = shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.fixture
def ws(tmp_path):
    if not DOCKER:
        pytest.skip("Docker is not available")
    container.ensure_image()
    workspace = Workspace(tmp_path / "ws", "qfit-ws-test" + uuid.uuid4().hex[:8], label="test-" + uuid.uuid4().hex[:8])
    yield workspace
    workspace.remove()


@pytest.fixture
def store(tmp_path):
    return ArtifactStore(tmp_path / "artifacts", "/api/sessions/s1/artifacts")


def png(color="red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, "PNG")
    return buffer.getvalue()


VEGA = {"$schema": "https://vega.github.io/schema/vega-lite/v5.json", "mark": "bar",
        "data": {"values": [{"depot": "Lyon", "cost": 3}]},
        "encoding": {"x": {"field": "depot"}, "y": {"field": "cost", "type": "quantitative"}}}
POINT = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [4.83, 45.76]}, "properties": {"name": "Lyon"}}]}
TABLE = {"columns": [{"name": "depot", "type": "text"}, {"name": "cost", "type": "number", "unit": "EUR"}],
         "rows": [["Lyon", 3.5]], "total_rows": 1}

GOOD = {
    "chart": ("cost.vl.json", json.dumps(VEGA).encode()),
    "map": ("depots.geojson", json.dumps(POINT).encode()),
    "table": ("cost.table.json", json.dumps(TABLE).encode()),
    "document": ("memo.md", "# Memo\n\nCosts fall by 12 %.".encode()),
    "file": ("model.xlsx", b"PK\x03\x04 not really a workbook"),
    "image": ("plot.png", png()),
    "html": ("widget.html", b"<!doctype html><p>Hello</p>"),
}


EXPECTED = {"chart": ("vega-lite", "json"), "map": ("geojson", "geojson"), "table": ("table", "json"),
            "document": ("markdown", "md"), "file": ("xlsx", "xlsx"), "image": ("png", "png"), "html": ("html", "html")}


@pytest.mark.parametrize("kind", outputs.TYPES)
def test_validate_accepts_each_type(kind):
    name, data = GOOD[kind]
    fmt, out, media_type, ext = validate(kind, name, data)
    assert (fmt, ext) == EXPECTED[kind] and out and media_type == outputs.MEDIA_TYPES[ext]


def test_vega_spec_with_url_data_refused():
    spec = {**VEGA, "layer": [{"mark": "line", "data": {"url": "https://example.com/x.csv"}}]}
    del spec["data"]
    with pytest.raises(ToolError, match="^Charts must carry their data inline as values; this one loads data from a "
                                        "URL.$"):
        validate("chart", "c.vl.json", json.dumps(spec).encode())


def test_full_vega_spec_refused():
    probe = {"$schema": "https://vega.github.io/schema/vega/v5.json", "repeat": ["x"],
             "data": [{"name": "t", "url": "http://127.0.0.1:8470/api/x"}], "marks": []}
    with pytest.raises(ToolError, match="^This is neither a Vega-Lite spec nor a Plotly figure.$"):
        validate("chart", "c.vl.json", json.dumps(probe).encode())
    with pytest.raises(ToolError, match="^This is neither a Vega-Lite spec nor a Plotly figure.$"):
        validate("chart", "c.json", json.dumps({**probe, "repeat": None, "data": [{"name": "t"}]}).encode())


def test_url_in_data_list_refused():
    spec = {**VEGA, "layer": [{"mark": "line", "data": [{"url": "http://127.0.0.1:8470/api/x"}]}]}
    with pytest.raises(ToolError, match="loads data from a URL"):
        validate("chart", "c.vl.json", json.dumps(spec).encode())


def test_json_nan_refused():
    table = {**TABLE, "rows": [["Lyon", float("nan")]]}
    with pytest.raises(ToolError, match="write null"):
        validate("table", "t.table.json", json.dumps(table).encode())


def test_plotly_detected():
    fig = {"data": [{"type": "bar", "x": ["a"], "y": [1]}], "layout": {"title": {"text": "Cost"}}}
    assert validate("chart", "c.plotly.json", json.dumps(fig).encode())[0] == "plotly"
    assert validate("chart", "c.vl.json", json.dumps(VEGA).encode())[0] == "vega-lite"
    with pytest.raises(ToolError, match="^This is neither a Vega-Lite spec nor a Plotly figure.$"):
        validate("chart", "c.json", b'{"title": "nothing"}')


def test_map_projected_coordinates_refused():
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [2.3e6, 4.8e6]}, "properties": {}}]}
    with pytest.raises(ToolError, match=r"^These coordinates are not longitude and latitude in EPSG:4326 \(one is "
                                        r"2300000.0, 4800000.0\); reproject with to_crs\(4326\).$"):
        validate("map", "m.geojson", json.dumps(fc).encode())


def test_map_style_names_missing_property_refused():
    ok = {**POINT, "style": {"label": "name", "tooltip": ["name"]}}
    assert validate("map", "m.geojson", json.dumps(ok).encode())[0] == "geojson"
    bad = {**POINT, "style": {"color_by": "name", "tooltip": ["name", "capacity"]}}
    with pytest.raises(ToolError, match="capacity"):
        validate("map", "m.geojson", json.dumps(bad).encode())


def test_map_highlight_and_table_footer():
    lit = {**POINT, "style": {"label": "name", "highlight": "name"}}
    assert validate("map", "m.geojson", json.dumps(lit).encode())[0] == "geojson"
    with pytest.raises(ToolError, match="chosen"):
        validate("map", "m.geojson", json.dumps({**POINT, "style": {"highlight": "chosen"}}).encode())
    width = len(TABLE["columns"])
    footed = {**TABLE, "footer": [["Total"] + [None] * (width - 1)]}
    assert json.loads(validate("table", "t.table.json", json.dumps(footed).encode())[1])["footer"] == footed["footer"]
    with pytest.raises(ToolError, match="footer"):
        validate("table", "t.table.json", json.dumps({**TABLE, "footer": [["Total"]] * 2 + [[]]}).encode())


def test_map_rule_style_accepted_and_checked():
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [4.83, 45.76]},
         "properties": {"name": "Lyon", "chosen": True, "rule": True}}]}
    ruled = {**fc, "style": {"label": "name", "highlight": "chosen", "rule": "rule"}}
    assert validate("map", "m.geojson", json.dumps(ruled).encode())[0] == "geojson"
    with pytest.raises(ToolError, match="spacing"):
        validate("map", "m.geojson", json.dumps({**fc, "style": {"rule": "spacing"}}).encode())
    with pytest.raises(ToolError, match=r"^The map style may only hold color_by, size_by, label, highlight, rule and "
                                        r"tooltip\.$"):
        validate("map", "m.geojson", json.dumps({**fc, "style": {"shade": "x"}}).encode())


def table_of(**fields) -> dict:
    return json.loads(validate("table", "t.table.json", json.dumps(fields).encode())[1])


def test_table_chosen_and_key():
    columns = [{"name": "Town", "type": "text"}, {"name": "Weekly pallets", "type": "number"},
               {"name": "Open", "type": "bool"}]
    rows = [["Leamington", 120, True], ["Rugby", 80, False]]
    table = table_of(columns=columns, rows=rows, total_rows=2, chosen="Open", key="Weekly pallets")
    assert (table["chosen"], table["key"]) == ("Open", "Weekly pallets")
    with pytest.raises(ToolError, match="true and false"):
        table_of(columns=columns, rows=rows, total_rows=2, chosen="Town")
    with pytest.raises(ToolError, match="no column"):
        table_of(columns=columns, rows=rows, total_rows=2, key="Visitors")


def test_identifier_columns_stay_text():
    table = json.loads(validate("table", "stores.csv", b"zip,store_id,visitors\n02134,7,1200\n")[1])
    assert [c["type"] for c in table["columns"]] == ["text", "text", "number"]
    assert table["rows"][0] == ["02134", "7", 1200]
    table = table_of(columns=[{"name": "ZIP", "type": "number", "format": "integer"}],
                     rows=[[2134], [None], [55401.0]], total_rows=3)
    assert table["columns"][0]["type"] == "text" and table["rows"] == [["2134"], [None], ["55401"]]
    assert all(is_identifier(n) for n in ("ZIP", "zip_code", "store_id", "Postcode", "FIPS", "FIPS code",
                                          "postal_code"))
    assert not any(is_identifier(n) for n in ("Paid", "Zipper", "Width", "zip_population", "Postal cost", "ID count"))
    table = json.loads(validate("table", "zips.csv", b"zip_population,Postal cost,ID count\n1200,3.5,4\n")[1])
    assert [c["type"] for c in table["columns"]] == ["number", "number", "number"]
    assert table["rows"][0] == [1200, 3.5, 4]


def test_table_csv_capped_with_total():
    csv = "depot;cost;open\n" + "".join(f"D{i};{i * 1.5};true\n" for i in range(80_000))
    fmt, data, media_type, ext = validate("table", "costs.csv", csv.encode())
    table = json.loads(data)
    assert (fmt, ext) == ("table", "json")
    assert len(table["rows"]) == 5000 and table["total_rows"] == 80_000
    types = {c["name"]: c["type"] for c in table["columns"]}
    assert types == {"depot": "text", "cost": "number", "open": "bool"}
    assert table["rows"][2] == ["D2", 3.0, True]


def test_document_must_be_utf8():
    with pytest.raises(ToolError, match="UTF-8"):
        validate("document", "memo.md", "Coût".encode("latin-1"))


def test_size_caps():
    spec = {**VEGA, "data": {"values": [{"depot": "x" * 100, "cost": 1}] * 30_000}}
    data = json.dumps(spec).encode()
    assert len(data) > 3 * MB
    with pytest.raises(ToolError, match="2 MB"):
        validate("chart", "c.vl.json", data)


def test_image_magic():
    assert validate("image", "a.png", png())[0] == "png"
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "JPEG")
    assert validate("image", "a.jpg", buffer.getvalue())[0] == "jpeg"
    assert validate("image", "a.svg", b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>')[0] == "svg"
    assert validate("image", "a.svg", b"<svg></svg>")[2].startswith("image/svg+xml")
    with pytest.raises(ToolError, match="PNG, JPEG or SVG"):
        validate("image", "a.png", b"GIF89a....")


def test_store_versions_by_title(store):
    a = store.add("Cost by depot", "chart", "vega-lite", "", b"{}", "json", "/workspace/outputs/a.vl.json", None)
    b = store.add("Cost by depot", "chart", "vega-lite", "Lower", b'{"a":1}', "json", "/workspace/outputs/a.vl.json",
                  None)
    c = store.add("Depots", "map", "geojson", "", b"{}", "geojson", "/workspace/outputs/d.geojson", None)
    assert [(x.id, x.version) for x in (a, b, c)] == [("a1", 1), ("a2", 2), ("a3", 1)]
    assert store.path(a).read_bytes() == b"{}" and a.name == f"{a.sha256}.json"
    data = store.event_data(b)
    assert data["url"] == "/api/sessions/s1/artifacts/a2"
    assert data["download_url"] == "/api/sessions/s1/artifacts/a2?download=1"
    assert "sha256" not in data and "name" not in data
    assert [x.id for x in store.records()] == ["a1", "a2", "a3"] and store.get("a2") == b


def test_store_skips_torn_line(store):
    store.add("One", "document", "markdown", "", b"# One", "md", "/workspace/outputs/one.md", None)
    with open(store.dir / "artifacts.jsonl", "a") as f:
        f.write('{"id": "a2", "tit')
    assert [x.id for x in store.records()] == ["a1"]
    assert store.add("Two", "document", "markdown", "", b"# Two", "md", "/workspace/outputs/two.md", None).id == "a2"
    assert [x.id for x in store.records()] == ["a1", "a2"]


def test_event_data_preview_urls(store):
    a = store.add("Deck", "file", "pptx", "", b"x", "pptx", "/workspace/outputs/d.pptx", {"pages": 2})
    assert store.event_data(a)["previews"] == {"pages": ["/api/sessions/s1/artifacts/a1/pages/1",
                                                         "/api/sessions/s1/artifacts/a1/pages/2"]}
    s = store.add("Book", "file", "xlsx", "", b"y", "xlsx", "/workspace/outputs/b.xlsx", {"sheets": True})
    assert store.event_data(s)["previews"] == {"sheets": "/api/sessions/s1/artifacts/a2/sheets"}
    assert store.page_path(a, 1).name == "a1-page-1.png" and store.sheets_path(s).name == "a2-sheets.json"


def write_output(ws, name: str, data: bytes) -> None:
    (ws.root / "outputs" / name).write_bytes(data)


async def test_publish_emits_output_event(ws, store):
    events = []
    write_output(ws, "cost.vl.json", json.dumps(VEGA).encode())
    first = await publish(ws, store, events.append, "/workspace/outputs/cost.vl.json", "chart", "Cost by depot")
    write_output(ws, "cost.vl.json", json.dumps({**VEGA, "mark": "line"}).encode())
    await publish(ws, store, events.append, "/workspace/outputs/cost.vl.json", "chart", "Cost by depot", "By month")
    assert json.loads(first[0]["text"]) == {"published": "a1", "title": "Cost by depot", "version": 1,
                                            "url": "/api/sessions/s1/artifacts/a1"}
    assert [e.type for e in events] == ["output", "output"]
    assert [e.data["version"] for e in events] == [1, 2]
    assert events[1].data["caption"] == "By month" and events[1].data["format"] == "vega-lite"
    assert events[0].agent == "orchestrator"


async def test_publish_keeps_the_change_note(ws, store):
    events = []
    write_output(ws, "cost.vl.json", json.dumps(VEGA).encode())
    await publish(ws, store, events.append, "/workspace/outputs/cost.vl.json", "chart", "Cost by depot")
    await publish(ws, store, events.append, "/workspace/outputs/cost.vl.json", "chart", "Cost by depot",
                  change="Adds Leamington Ramp.")
    await publish(ws, store, events.append, "/workspace/outputs/cost.vl.json", "chart", "Cost by depot", change=None)
    assert [e.data["change"] for e in events] == ["", "Adds Leamington Ramp.", ""]
    assert store.records()[1].change == "Adds Leamington Ramp."


def test_old_artifact_lines_still_load(store):
    old = {"id": "a1", "title": "Depots", "type": "map", "format": "geojson", "caption": "", "version": 1,
           "sha256": "0" * 64, "name": "0.geojson", "source": "/workspace/outputs/d.geojson", "bytes": 2,
           "media_type": "application/geo+json", "at": 1.0, "previews": None}
    (store.dir / "artifacts.jsonl").write_text(json.dumps(old) + "\n")
    assert [(a.id, a.change) for a in store.records()] == [("a1", "")]


async def test_publish_refuses_outside_outputs_and_symlink(ws, store):
    (ws.root / "work" / "x.json").write_text(json.dumps(VEGA))
    with pytest.raises(ToolError, match=r"^Publish files from /workspace/outputs; move it there first\.$"):
        await publish(ws, store, lambda e: None, "/workspace/work/x.json", "chart", "X")
    (ws.root / "outputs" / "p.json").symlink_to("/etc/passwd")
    with pytest.raises(ToolError, match=r"^No file at /workspace/outputs/p\.json\.$"):
        await publish(ws, store, lambda e: None, "/workspace/outputs/p.json", "chart", "X")
    assert store.records() == []


async def test_publish_returns_screenshot_or_reason(ws, store):
    events = []
    write_output(ws, "memo.md", b"# Memo")

    async def shot(a):
        return png("blue")

    async def no_shot(a):
        return "the browser timed out"

    blocks = await publish(ws, store, events.append, "/workspace/outputs/memo.md", "document", "Memo", render=shot)
    assert blocks[1] == {"type": "text", "text": "This is the output as the viewer sees it. Check it before you "
                                                 "describe it."}
    assert blocks[2]["type"] == "image" and base64.b64decode(blocks[2]["data"]) == png("blue")
    blocks = await publish(ws, store, events.append, "/workspace/outputs/memo.md", "document", "Memo", render=no_shot)
    assert blocks[-1] == {"type": "text", "text": "The rendered view could not be captured: the browser timed out"}
    assert len(store.records()) == 2 and len(events) == 2


async def test_file_preview_pages(ws, store):
    script = ("from pptx import Presentation\np = Presentation()\n"
              "for i in range(3):\n    p.slides.add_slide(p.slide_layouts[1]).shapes.title.text = f'Slide {i}'\n"
              "p.save('/workspace/outputs/deck.pptx')")
    assert ws.exec(["python", "-c", script]).exit_code == 0
    events = []
    await publish(ws, store, events.append, "/workspace/outputs/deck.pptx", "file", "Board deck")
    a, = store.records()
    assert a.previews == {"pages": 3, "total": 3} and a.format == "pptx"
    for n in (1, 2, 3):
        assert store.page_path(a, n).read_bytes().startswith(b"\x89PNG")
    assert len(events[0].data["previews"]["pages"]) == 3 and events[0].data["previews"]["total_pages"] == 3


@pytest.mark.parametrize("stdout", [b'{"pages": 2000}', b'{"pages": "3"}', b'{"pages": true}', b'"x"', b"[1]",
                                    b'{"pages": 1}', b'{"sheets": 1}'])
async def test_untrusted_preview_output_never_blocks(tmp_path, store, monkeypatch, stdout):
    ws = Workspace(tmp_path / "ws", "unused", "unused")
    data = b"%PDF-1.4 x"
    (ws.root / "outputs" / "r.pdf").write_bytes(data)
    folder = ws.root / ".previews" / hashlib.sha256(data).hexdigest()[:12]
    folder.mkdir()
    (folder / "page-1.png").write_bytes(b"<html>not a png</html>")
    (folder / "sheets.json").write_text('{"not": "a list"}')
    monkeypatch.setattr(ws, "exec", lambda *a, **k: ExecResult(stdout, b"", 0, False, 0))
    events = []
    blocks = await publish(ws, store, events.append, "/workspace/outputs/r.pdf", "file", "Report")
    assert store.records()[0].previews is None and len(events) == 1
    assert blocks[-1]["text"].startswith("No preview could be made of this file")


async def test_publish_needs_title(ws, store):
    with pytest.raises(ToolError, match="title"):
        await publish(ws, store, lambda e: None, "/workspace/outputs/x.md", "document", "  ")


async def test_planted_workspace_module_is_ignored(ws, store):
    (ws.root / "work" / "workspace.py").write_text('print(\'{"pages": 2000}\')\n')
    script = ("from pptx import Presentation\np = Presentation()\np.slides.add_slide(p.slide_layouts[1])\n"
              "p.save('/workspace/outputs/deck.pptx')")
    assert ws.exec(["python", "-c", script]).exit_code == 0
    await publish(ws, store, lambda e: None, "/workspace/outputs/deck.pptx", "file", "Deck")
    assert store.records()[0].previews == {"pages": 1, "total": 1}


async def test_file_preview_failure_still_publishes(ws, store):
    write_output(ws, "broken.pdf", b"%PDF-1.4 this is not a real pdf")
    events = []
    blocks = await publish(ws, store, events.append, "/workspace/outputs/broken.pdf", "file", "Broken")
    assert store.records()[0].previews is None and len(events) == 1
    assert "preview" in blocks[-1]["text"]


def test_record_fit_validates_and_emits():
    events = []
    out = record_fit(events.append, "partly_fits", "Choosing depots that must be 30 km apart", ["Weighted by demand"],
                     "Part of this problem fits Pasqal's machine.")
    assert out == {"recorded": "partly_fits"}
    e, = events
    assert e.type == "fit" and e.data == {"verdict": "partly_fits", "core": "Choosing depots that must be 30 km apart",
                                          "reasons": ["Weighted by demand"],
                                          "sentence": "Part of this problem fits Pasqal's machine."}
    with pytest.raises(ToolError):
        record_fit(events.append, "maybe", "", [], "A sentence.")
    with pytest.raises(ToolError):
        record_fit(events.append, "fits", "", [], "  ")
    assert len(events) == 1


def test_workbook_preview_counts_every_sheet(tmp_path, monkeypatch):
    import importlib.util
    import sys
    import types

    class Sheet:
        height = 10_001  # rows in the sheet, its header row included

        def to_python(self, nrows):
            return [["depot", "cost"], ["Lyon", 3]]

    class Book:
        sheet_names = [f"Sheet{n}" for n in range(1, 6)]

        @staticmethod
        def from_path(path):
            return Book()

        def get_sheet_by_name(self, name):
            return Sheet()

    monkeypatch.setitem(sys.modules, "python_calamine", types.SimpleNamespace(CalamineWorkbook=Book))
    spec = importlib.util.spec_from_file_location("workspace_under_test", container.DOCKERFILE_DIR / "workspace.py")
    workspace = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workspace)

    assert workspace.preview(str(tmp_path / "book.xlsx"), str(tmp_path / "book")) == {"sheets": 3}
    grids = json.loads((tmp_path / "book" / "sheets.json").read_text())
    assert [g["name"] for g in grids] == ["Sheet1", "Sheet2", "Sheet3"]
    assert [g["sheets_in_book"] for g in grids] == [5, 5, 5]
    assert [g["total_rows"] for g in grids] == [10_000] * 3

    (tmp_path / "costs.csv").write_text("depot,cost\nLyon,3\n")
    workspace.preview(str(tmp_path / "costs.csv"), str(tmp_path / "costs"))
    [grid] = json.loads((tmp_path / "costs" / "sheets.json").read_text())
    assert "sheets_in_book" not in grid and grid["rows"] == [["Lyon", "3"]]


TOWNS = "town,lat,lon\n" + "".join(f"Town {n},52.{n:02d},-1.{n:02d}\n" for n in range(16))


def input_session(tmp_path, name: str, data: bytes):
    """A session folder holding one input file, as the site lays it out."""
    inputs = tmp_path / "session" / "workspace" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / name).write_bytes(data)
    return tmp_path / "session"


def kept(session, data: bytes):
    return session / outputs.INPUT_PREVIEWS / hashlib.sha256(data).hexdigest()[:12]


def test_input_preview_csv_counts_rows(tmp_path):
    data = TOWNS.encode()
    session = input_session(tmp_path, "towns.csv", data)
    meta = outputs.make_input_preview(session, "towns.csv", None)
    assert meta == {"key": hashlib.sha256(data).hexdigest()[:12], "format": "csv", "bytes": len(data),
                    "previews": {"sheets": True}}
    sheet, = json.loads((kept(session, data) / "sheets.json").read_text())
    assert sheet["name"] == "towns" and sheet["columns"] == ["town", "lat", "lon"]
    assert len(sheet["rows"]) == 16 and sheet["total_rows"] == 16 and sheet["rows"][0] == ["Town 0", "52.00", "-1.00"]


def test_input_preview_csv_keeps_first_rows_and_counts_all(tmp_path):
    data = ("n\n" + "".join(f"{i}\n" for i in range(500))).encode()
    session = input_session(tmp_path, "many.csv", data)
    outputs.make_input_preview(session, "many.csv", None)
    sheet, = json.loads((kept(session, data) / "sheets.json").read_text())
    assert len(sheet["rows"]) == 200 and sheet["total_rows"] == 500


def test_input_preview_tsv(tmp_path):
    data = b"a\tb\n1\t2\n"
    session = input_session(tmp_path, "t.tsv", data)
    assert outputs.make_input_preview(session, "t.tsv", None)["previews"] == {"sheets": True}
    sheet, = json.loads((kept(session, data) / "sheets.json").read_text())
    assert sheet["columns"] == ["a", "b"] and sheet["rows"] == [["1", "2"]]


def test_input_preview_json_is_indented(tmp_path):
    data = b'{"a":1}'
    session = input_session(tmp_path, "x.json", data)
    assert outputs.make_input_preview(session, "x.json", None)["previews"] == {"text": True, "cut": False}
    assert (kept(session, data) / "text.txt").read_text() == '{\n  "a": 1\n}'


def test_input_preview_text_cut(tmp_path):
    data = ("é" * 250_000).encode()
    session = input_session(tmp_path, "notes.txt", data)
    assert outputs.make_input_preview(session, "notes.txt", None)["previews"] == {"text": True, "cut": True}
    assert (kept(session, data) / "text.txt").read_text(encoding="utf-8") == "é" * 200_000


def test_input_preview_bad_csv_has_none(tmp_path):
    data = b'a\n"' + b"x" * 200_000 + b'"\n'
    session = input_session(tmp_path, "huge.csv", data)
    assert outputs.make_input_preview(session, "huge.csv", None)["previews"] is None


def test_input_preview_pdf_needs_workspace(tmp_path):
    data = b"%PDF-1.4 x"
    session = input_session(tmp_path, "r.pdf", data)
    assert outputs.make_input_preview(session, "r.pdf", None)["previews"] is None
    assert not (session / outputs.INPUT_PREVIEWS).exists()


def test_input_preview_is_kept(tmp_path, monkeypatch):
    data = b"%PDF-1.4 x"
    session = input_session(tmp_path, "r.pdf", data)
    ws = Workspace(session / "workspace", "unused", "unused")
    calls = []
    monkeypatch.setattr(outputs, "_previews", lambda *a: calls.append(a) or ({"pages": 1}, {"page-1": png()}))
    first = outputs.make_input_preview(session, "r.pdf", ws)
    assert first["previews"] == {"pages": 1} and len(calls) == 1
    assert outputs.make_input_preview(session, "r.pdf", ws) == first and len(calls) == 1


def test_input_preview_missing_raises(tmp_path):
    session = input_session(tmp_path, "a.csv", b"a\n")
    for name in ("b.csv", "../events.jsonl"):
        with pytest.raises(ToolError):
            outputs.make_input_preview(session, name, None)


async def test_input_preview_pdf_pages(tmp_path):
    if not DOCKER:
        pytest.skip("Docker is not available")
    container.ensure_image()
    session = tmp_path / "session"
    ws = Workspace(session / "workspace", "qfit-ws-test" + uuid.uuid4().hex[:8], label="test-" + uuid.uuid4().hex[:8])
    try:
        script = ("import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
                  "from matplotlib.backends.backend_pdf import PdfPages\n"
                  "with PdfPages('/workspace/work/r.pdf') as pdf:\n    for i in range(8):\n"
                  "        f = plt.figure()\n        f.text(0.5, 0.5, f'Page {i}')\n        pdf.savefig(f)\n"
                  "        plt.close(f)")
        assert ws.exec(["python", "-c", script]).exit_code == 0
        data = (ws.root / "work" / "r.pdf").read_bytes()
        (ws.root / "inputs" / "r.pdf").write_bytes(data)
        meta = outputs.make_input_preview(session, "r.pdf", ws)
        assert meta["previews"] == {"pages": 6, "total": 8} and meta["format"] == "pdf"
        for n in range(1, 7):
            assert (kept(session, data) / f"page-{n}.png").read_bytes().startswith(b"\x89PNG")
    finally:
        ws.remove()


def test_input_preview_converts_once_when_asked_twice_at_once(tmp_path, monkeypatch):
    import threading

    data = b"%PDF-1.4 x"
    session = input_session(tmp_path, "r.pdf", data)
    ws = Workspace(session / "workspace", "unused", "unused")
    calls = []

    def convert(ws, path, sha):
        calls.append(path)
        time.sleep(0.3)
        return {"pages": 1, "total": 1}, {"page-1": png()}

    monkeypatch.setattr(outputs, "_previews", convert)
    found = []
    threads = [threading.Thread(target=lambda: found.append(outputs.make_input_preview(session, "r.pdf", ws)))
               for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and [f["previews"] for f in found] == [{"pages": 1, "total": 1}] * 2


def test_input_preview_failed_conversion_is_tried_again(tmp_path, monkeypatch):
    data = b"%PDF-1.4 x"
    session = input_session(tmp_path, "r.pdf", data)
    ws = Workspace(session / "workspace", "unused", "unused")
    results = [ToolError("it took longer than 120 seconds"), ({"pages": 1, "total": 1}, {"page-1": png()})]

    def convert(ws, path, sha):
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(outputs, "_previews", convert)
    assert outputs.make_input_preview(session, "r.pdf", ws)["previews"] is None
    assert outputs.make_input_preview(session, "r.pdf", ws)["previews"] == {"pages": 1, "total": 1}
