import base64
import io
import shutil
import subprocess
import time
import uuid

import pytest
from PIL import Image

from qfit.agent import computer, container
from qfit.agent.computer import clip, numbered, replace_once
from qfit.agent.container import ExecResult, Workspace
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


def text_of(blocks: list[dict]) -> str:
    assert len(blocks) == 1 and blocks[0]["type"] == "text"
    return blocks[0]["text"]


def test_numbered_offsets_and_long_lines():
    out = numbered("a\nb\nc\nd\ne", 3, 2)
    assert out == "     3\tc\n     4\td\n[1 more lines; read with offset to see them]"
    long = numbered("x" * 2500, 1, 10)
    assert long == "     1\t" + "x" * 2000 + " [line cut]"


def test_replace_once_rules():
    with pytest.raises(ToolError, match=r"^old_string was not found in the file\.$"):
        replace_once("abc", "z", "y", False)
    with pytest.raises(ToolError, match=r"^old_string occurs 2 times; add surrounding lines to make it unique, "
                                        r"or set replace_all\.$"):
        replace_once("a a", "a", "b", False)
    with pytest.raises(ToolError, match=r"^old_string and new_string are the same\.$"):
        replace_once("a", "a", "a", False)
    assert replace_once("a a a", "a", "b", True) == ("b b b", 3)
    assert replace_once("one two", "two", "three", False) == ("one three", 1)


def test_clip_marks_cut():
    out = clip("x" * 40_000)
    assert out == "x" * 30_000 + "\n[output cut: 10000 more characters]"
    assert clip("short") == "short"


class NoShell:
    """A workspace whose shell must never be reached."""

    def exec(self, *args, **kwargs):
        raise AssertionError("the command must not run")

    def background(self, *args, **kwargs):
        raise AssertionError("the command must not start")


@pytest.mark.parametrize("command", ["python solve.py &", "python a.py &  ", "nohup python a.py > log",
                                     "setsid python a.py", "a &\nb", "(sleep 5; echo hi) &"])
@pytest.mark.parametrize("in_background", [False, True])
def test_bash_refuses_self_backgrounding(command, in_background):
    assert computer.backgrounds_itself(command)
    with pytest.raises(ToolError) as e:
        computer.bash(NoShell(), command, run_in_background=in_background)
    assert str(e.value) == computer.BACKGROUND
    for command in ("a && b", "cmd 2>&1 | tee log", "cmd &> log", "echo done", "x=1; y=2"):
        assert not computer.backgrounds_itself(command)


def test_bash_runs_in_work_dir(ws):
    out = computer.bash(ws, "pwd; echo oops >&2; exit 3", description="Show the folder")
    assert out == {"output": "/workspace/work\noops\n", "exit_code": 3, "timed_out": False}


def test_bash_timeout_in_milliseconds(ws, monkeypatch):
    out = computer.bash(ws, "sleep 5", timeout=1000)
    assert out["timed_out"] is True
    assert out["note"] == "The command was stopped after 1 seconds."
    seen = {}

    def spy(argv, stdin=None, timeout_s=120, workdir="/workspace/work"):
        seen["timeout_s"] = timeout_s
        return ExecResult(b"", b"", 0, False, 0)

    monkeypatch.setattr(ws, "exec", spy)
    computer.bash(ws, "true", timeout=10_000_000)
    assert seen["timeout_s"] == 600
    computer.bash(ws, "true")
    assert seen["timeout_s"] == 120


def test_bash_says_when_memory_ran_out(ws, monkeypatch):
    monkeypatch.setattr(ws, "exec", lambda *a, **k: ExecResult(b"Killed\n", b"", 137, False, 0))
    found = iter([None, "limit", "machine", None, None, None])
    monkeypatch.setattr(ws, "new_oom_kills", lambda: next(found))
    note = computer.bash(ws, "python big.py")["note"]
    assert note.startswith("Out of memory: during this command,") and "workspace's 4 GB memory limit" in note
    note = computer.bash(ws, "ls")["note"]  # found before the command ran: a background job, not this one
    assert note.startswith("Out of memory: since your previous bash command") and "whole server ran short" in note
    assert "note" not in computer.bash(ws, "true")


def test_bash_background_returns_log(ws):
    out = computer.bash(ws, "echo started; sleep 1; echo finished", run_in_background=True)
    job = out["job_id"]
    assert out["log"] == f"/workspace/.jobs/{job}.log"
    assert out["note"] == (f"Running in the background. Read the log file to follow it; /workspace/.jobs/{job}.exit "
                           "appears with the exit code when it finishes.")
    deadline = time.monotonic() + 30
    while ws.job_done(job) is None:
        assert time.monotonic() < deadline
        time.sleep(0.2)
    assert ws.job_done(job) == 0
    assert (ws.root / ".jobs" / f"{job}.log").read_text() == "started\nfinished\n"


def test_bash_output_cut_at_30000(ws):
    out = computer.bash(ws, "head -c 40000 /dev/zero | tr '\\0' x")
    assert out["exit_code"] == 0
    assert out["output"] == "x" * 30_000 + "\n[output cut: 10000 more characters]"


def test_read_text_numbered(ws):
    (ws.root / "work" / "notes.txt").write_text("".join(f"line {n}\n" for n in range(1, 2006)))
    out = text_of(computer.read(ws, "notes.txt"))
    lines = out.split("\n")
    assert lines[0] == "     1\tline 1" and lines[1999] == "  2000\tline 2000"
    assert lines[-1] == "[5 more lines; read with offset to see them]"
    tail = text_of(computer.read(ws, "/workspace/work/notes.txt", offset=2004, limit=10))
    assert tail == "  2004\tline 2004\n  2005\tline 2005"
    with pytest.raises(ToolError, match=r"^No file at /workspace/work/missing\.txt\.$"):
        computer.read(ws, "missing.txt")
    (ws.root / "work" / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(ToolError, match=r"^/workspace/work/blob\.bin is a binary file; inspect it with bash\.$"):
        computer.read(ws, "blob.bin")


def test_read_latin1_csv(ws):
    (ws.root / "inputs" / "sites.csv").write_bytes("site;city\nDépôt 1;Orléans\n".encode("latin-1"))
    out = text_of(computer.read(ws, "/workspace/inputs/sites.csv"))
    assert out == "[read as Latin-1]\n     1\tsite;city\n     2\tDépôt 1;Orléans"


def test_read_png_returns_image_block(ws):
    buffer = io.BytesIO()
    Image.new("RGB", (3000, 1000), "red").save(buffer, "PNG")
    (ws.root / "outputs" / "wide.png").write_bytes(buffer.getvalue())
    blocks = computer.read(ws, "/workspace/outputs/wide.png")
    assert len(blocks) == 1 and blocks[0]["type"] == "image" and blocks[0]["mimeType"] == "image/png"
    image = Image.open(io.BytesIO(base64.b64decode(blocks[0]["data"])))
    assert image.size[0] == 1568 and image.size[1] <= 1568
    small = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(small, "JPEG")
    (ws.root / "outputs" / "small.jpg").write_bytes(small.getvalue())
    block = computer.read(ws, "/workspace/outputs/small.jpg")[0]
    assert block["mimeType"] == "image/jpeg" and base64.b64decode(block["data"]) == small.getvalue()


DOCS = """
import docx, openpyxl
import matplotlib.pyplot as plt
d = docx.Document()
d.add_paragraph("Quarterly depot review")
t = d.add_table(rows=1, cols=2)
t.cell(0, 0).text, t.cell(0, 1).text = "Lyon", "40"
d.save("report.docx")
wb = openpyxl.Workbook()
wb.active.title = "Sites"
wb.active.append(["site", "trucks"])
wb.create_sheet("Lanes").append(["lane", "km"])
wb.create_sheet("Costs").append(["item", "eur"])
wb.save("book.xlsx")
fig = plt.figure()
fig.text(0.1, 0.5, "Fleet summary")
fig.savefig("summary.pdf")
"""


def test_read_pdf_docx_xlsx_extracts(ws):
    result = ws.exec(["python", "-c", DOCS], timeout_s=120)
    assert result.exit_code == 0, result.stderr.decode()
    docx_out = text_of(computer.read(ws, "report.docx"))
    assert docx_out == "     1\tQuarterly depot review\n     2\tLyon\t40"
    pdf_out = text_of(computer.read(ws, "summary.pdf"))
    assert pdf_out.startswith("     1\t--- page 1 ---\n") and "Fleet summary" in pdf_out
    assert "Sites" in text_of(computer.read(ws, "book.xlsx"))


def test_read_missing_document_says_no_file(ws):
    for name in ("gone.docx", "gone.xlsx", "gone.xls", "gone.pdf"):
        with pytest.raises(ToolError, match=rf"^No file at /workspace/work/{name}\.$"):
            computer.read(ws, name)


def test_read_pdf_without_text_layer_says_so(ws):
    result = ws.exec(["python", "-c", "from PIL import Image\nImage.new('RGB', (200, 200), 'white').save('scan.pdf')"])
    assert result.exit_code == 0, result.stderr.decode()
    out = text_of(computer.read(ws, "scan.pdf"))
    assert out == "This PDF has 1 pages and no text layer; it may be a scan."


def test_read_xlsx_lists_every_sheet(ws):
    result = ws.exec(["python", "-c", DOCS], timeout_s=120)
    assert result.exit_code == 0, result.stderr.decode()
    out = text_of(computer.read(ws, "/workspace/work/book.xlsx"))
    for sheet in ("Sites", "Lanes", "Costs"):
        assert f"=== {sheet} (" in out


def test_write_then_edit_round_trip(ws):
    assert computer.write(ws, "deep/new/plan.py", "x = 1\ny = 2\n") == {"path": "/workspace/work/deep/new/plan.py",
                                                                       "bytes": 12}
    assert (ws.root / "work" / "deep" / "new" / "plan.py").read_text() == "x = 1\ny = 2\n"
    assert computer.edit(ws, "deep/new/plan.py", "y = 2", "y = 3") == {"path": "/workspace/work/deep/new/plan.py",
                                                                       "replacements": 1}
    assert (ws.root / "work" / "deep" / "new" / "plan.py").read_text() == "x = 1\ny = 3\n"
    computer.write(ws, "/workspace/outputs/r.md", "é é")
    assert computer.edit(ws, "/workspace/outputs/r.md", "é", "e", replace_all=True)["replacements"] == 2
    assert (ws.root / "outputs" / "r.md").read_text() == "e e"
    with pytest.raises(ToolError, match=r"^old_string was not found in the file\.$"):
        computer.edit(ws, "/workspace/outputs/r.md", "zzz", "y")


def test_write_refuses_read_only_and_outside(ws):
    for area in ("inputs", "quantum"):
        with pytest.raises(ToolError, match=rf"^/workspace/{area} is read-only\.$"):
            computer.write(ws, f"/workspace/{area}/a", "x")
        with pytest.raises(ToolError, match=rf"^/workspace/{area} is read-only\.$"):
            computer.edit(ws, f"/workspace/{area}/a", "x", "y")
    with pytest.raises(ToolError, match=r"^Paths must be inside /workspace\.$"):
        computer.write(ws, "/etc/x", "x")
    assert not (ws.root / "inputs" / "a").exists()


def test_glob_and_grep_modes(ws):
    computer.write(ws, "a.py", "import os\nprint('depot')\n")
    computer.write(ws, "lib/b.py", "depot = 1\ndepot += 1\n")
    computer.write(ws, "/workspace/outputs/c.md", "no match here\n")
    computer.write(ws, "/workspace/.home/hidden.py", "depot\n")
    assert computer.glob(ws, "*.py") == {"files": ["/workspace/work/a.py", "/workspace/work/lib/b.py"], "more": 0}
    assert computer.glob(ws, "lib/*.py") == {"files": ["/workspace/work/lib/b.py"], "more": 0}
    assert computer.glob(ws, "**/*.py", path="/workspace") == {
        "files": ["/workspace/work/a.py", "/workspace/work/lib/b.py"], "more": 0}
    assert computer.glob(ws, "*.md", path="/workspace/outputs") == {"files": ["/workspace/outputs/c.md"], "more": 0}
    ws.exec(["bash", "-c", "mkdir many && cd many && touch f{1..250}.txt"])
    many = computer.glob(ws, "*.txt", path="many")
    assert len(many["files"]) == 200 and many["more"] == 50 and many["files"] == sorted(many["files"])
    files = computer.grep(ws, "depot", path="/workspace")["output"].split("\n")
    assert files == ["/workspace/work/a.py", "/workspace/work/lib/b.py"]
    content = computer.grep(ws, "depot", path="lib", output_mode="content")["output"]
    assert content == "/workspace/work/lib/b.py:1:depot = 1\n/workspace/work/lib/b.py:2:depot += 1"
    count = computer.grep(ws, "depot", glob="b.py", output_mode="count")["output"]
    assert count == "/workspace/work/lib/b.py:2"
    assert computer.grep(ws, "-not-there") == {"output": "", "note": "No matches."}
    with pytest.raises(ToolError):
        computer.grep(ws, "depot", output_mode="lines")
    computer.write(ws, "-dash.py", "depot\n")
    assert computer.glob(ws, "-*.py") == {"files": ["/workspace/work/-dash.py"], "more": 0}


def test_todo_write_validates():
    good = [{"content": "Read the inputs", "status": "completed", "activeForm": "Reading the inputs"},
            {"content": "Fit the model", "status": "in_progress", "activeForm": "Fitting the model"}]
    assert computer.todo_write(None, good) == {"ok": True}
    for bad in ({"content": "Chart it", "status": "done", "activeForm": "Charting it"},
                {"content": "Chart it", "status": "pending"},
                {"content": "Chart it", "status": "pending", "activeForm": "Charting it", "extra": 1}):
        with pytest.raises(ToolError, match="Todo 3"):
            computer.todo_write(None, good + [bad])
    with pytest.raises(ToolError, match="Todo 1"):
        computer.todo_write(None, ["not a dict"])


def test_tool_tables_match():
    names = {"bash", "read", "write", "edit", "glob", "grep", "todo_write"}
    assert set(computer.TOOLS) == set(computer.SCHEMAS) == set(computer.DESCRIPTIONS) == names
    for name, schema in computer.SCHEMAS.items():
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])
    assert "milliseconds" in computer.DESCRIPTIONS["bash"]
    assert all("\u2014" not in d for d in computer.DESCRIPTIONS.values())


def test_huge_image_is_refused_before_decoding(monkeypatch):
    import struct
    import zlib

    def png_header(width: int, height: int) -> bytes:
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", b"") + chunk(b"IEND", b"")

    def no_decoding(*a, **kw):
        raise AssertionError("the pixels were decoded")

    from PIL import ImageFile

    monkeypatch.setattr(ImageFile.ImageFile, "load", no_decoding)
    with pytest.raises(ToolError, match="20000 by 2001 pixels, too large to view"):
        computer._image("/workspace/inputs/scan.png", png_header(20_000, 2001))
