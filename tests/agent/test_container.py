import json
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid

import pytest

from qfit.agent import computer, container
from qfit.agent.container import Workspace, confined_open, to_container
from qfit.agent.errors import ToolError

DOCKER = shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def _workspace(tmp_path, **kwargs):
    if not DOCKER:
        pytest.skip("Docker is not available")
    container.ensure_image()
    return Workspace(tmp_path / "ws", "qfit-ws-test" + uuid.uuid4().hex[:8], label="test-" + uuid.uuid4().hex[:8],
                     **kwargs)


@pytest.fixture
def ws(tmp_path):
    workspace = _workspace(tmp_path)
    yield workspace
    workspace.remove()


def run_ok(ws: Workspace, argv: list[str], **kwargs) -> str:
    result = ws.exec(argv, **kwargs)
    assert result.exit_code == 0, result.stderr.decode()
    return result.stdout.decode()


def python(ws: Workspace, code: str) -> str:
    return run_ok(ws, ["python", "-c", code])


def containers(name: str) -> str:
    return subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^{name}$"], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_to_container_paths():
    assert to_container("a.py") == "/workspace/work/a.py"
    assert to_container("/workspace/outputs/x") == "/workspace/outputs/x"
    assert to_container("/workspace") == "/workspace"
    for bad in ("/workspace/../etc/passwd", "/etc/passwd", "../../etc", "/workspacex/a"):
        with pytest.raises(ToolError, match="Paths must be inside /workspace."):
            to_container(bad)
    assert container.area_of("/workspace/work/a.py") == "work"
    assert container.area_of("/workspace") == ""


def test_image_hash_changes_with_helper(tmp_path, monkeypatch):
    before = container.image_hash()
    assert len(before) == 12
    copy = tmp_path / "workspace"
    shutil.copytree(container.DOCKERFILE_DIR, copy)
    monkeypatch.setattr(container, "DOCKERFILE_DIR", copy)
    assert container.image_hash() == before
    (copy / "workspace.py").write_text((copy / "workspace.py").read_text() + "\n# changed\n")
    assert container.image_hash() != before


def test_instance_label_depends_on_runs_dir(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert container.instance_label(a) != container.instance_label(b)
    assert container.instance_label(a) == container.instance_label(tmp_path / "x" / ".." / "a")
    assert len(container.instance_label(a)) == 12


def test_confined_open_refuses_fifo(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "real.txt").write_text("hello")
    old = signal.signal(signal.SIGALRM, lambda *_: pytest.fail("confined_open blocked on a FIFO"))
    signal.alarm(5)
    try:
        with pytest.raises(ToolError, match=r"^No file at /workspace/pipe\.$"):
            confined_open(tmp_path, "pipe", 1000)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert confined_open(tmp_path, "real.txt", 1000) == b"hello"
    for bad in ("/etc/passwd", "../x", "a/../../x"):
        with pytest.raises(ToolError, match="That path is not allowed."):
            confined_open(tmp_path, bad, 1000)
    (tmp_path / "big").write_bytes(b"x" * (1_048_576 + 1))
    with pytest.raises(ToolError, match=r"^/workspace/big is larger than 1 MB\.$"):
        confined_open(tmp_path, "big", 1_048_576)


def test_runs_as_host_user_and_files_are_ours(ws):
    assert run_ok(ws, ["id", "-u"]).strip() == str(os.getuid())
    run_ok(ws, ["touch", "/workspace/outputs/mine"])
    assert (ws.root / "outputs" / "mine").stat().st_uid == os.getuid()


def test_no_network(ws):
    result = ws.exec(["python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), 2)"])
    assert result.exit_code != 0


def test_read_only_areas_and_root(ws):
    for path in ("/workspace/inputs/x", "/workspace/reference/x", "/workspace/quantum/x", "/usr/x"):
        assert ws.exec(["touch", path]).exit_code != 0, path
    for path in ("/workspace/outputs/x", "/tmp/x"):
        assert ws.exec(["touch", path]).exit_code == 0, path


def test_limits(ws):
    cat = lambda path: run_ok(ws, ["cat", path]).strip()  # noqa: E731
    assert cat("/sys/fs/cgroup/cpu.max") == "200000 100000"
    assert cat("/sys/fs/cgroup/memory.max") == "4294967296"
    assert cat("/proc/self/oom_score_adj") == "500"
    assert cat("/sys/fs/cgroup/pids.max") == "256"


@pytest.fixture
def small_ws(tmp_path):
    """A workspace with a 256 MB limit, so going over it is cheap."""
    workspace = _workspace(tmp_path, memory_mb=256)
    yield workspace
    workspace.remove()


GROW = "python -c 'x = bytearray(512 * 2**20); x[::4096] = bytes(len(x[::4096]))'"


def test_out_of_memory_reported_once(small_ws):
    # bash outlives its killed child and exits 0, so only the kernel's count shows what happened
    result = small_ws.exec(["bash", "-c", GROW + "; echo still here"])
    assert result.exit_code == 0 and b"still here" in result.stdout
    assert small_ws.new_oom_kills() == "limit"
    assert small_ws.new_oom_kills() is None


def test_out_of_memory_in_background_job_reported_on_next_command(small_ws):
    job = small_ws.background(GROW)
    deadline = time.monotonic() + 30
    while small_ws.job_done(job) is None:
        assert time.monotonic() < deadline
        time.sleep(0.2)
    small_ws.exec(["true"])  # another tool's command in between must not use the kill up
    assert computer.bash(small_ws, "true")["note"].startswith("Out of memory")


def test_out_of_memory_counted_once_across_threads(small_ws):
    small_ws.exec(["bash", "-c", GROW])
    seen = []
    threads = [threading.Thread(target=lambda: seen.append(small_ws.new_oom_kills())) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen.count("limit") == 1 and seen.count(None) == 7


def test_out_of_memory_seen_by_a_new_object_for_a_running_container(small_ws):
    small_ws.exec(["true"])
    again = Workspace(small_ws.root, small_ws.name, small_ws.label, memory_mb=256)
    assert computer.bash(again, GROW)["note"].startswith("Out of memory")


def test_out_of_memory_limit_or_machine(tmp_path, monkeypatch):
    ws = Workspace(tmp_path / "ws", "qfit-ws-none", label="none")
    # baseline, limit, machine, nothing new, "oom" rose before its kill landed, then the kill
    counts = iter([(0, 0), (1, 1), (1, 2), (1, 2), (2, 2), (2, 3)])
    monkeypatch.setattr(ws, "_oom_counts", lambda: next(counts))
    assert [ws.new_oom_kills() for _ in range(6)] == [None, "limit", "machine", None, None, "limit"]


def test_out_of_memory_still_seen_after_the_container_was_stopped(small_ws):
    # e.g. dockerd restarted (no live-restore): the container exits and the next command starts it again
    small_ws.exec(["true"])
    small_ws.new_oom_kills()
    subprocess.run(["docker", "stop", "-t", "0", small_ws.name], capture_output=True, check=True)
    assert small_ws.new_oom_kills() is None
    assert computer.bash(small_ws, GROW + "; echo still here")["note"].startswith("Out of memory: during this command")


def test_exec_works_and_no_note_when_cgroups_are_elsewhere(small_ws, monkeypatch):
    monkeypatch.setattr(container, "_systemd_cgroups", False)
    out = computer.bash(small_ws, GROW + "; echo still here")
    assert "still here" in out["output"] and "note" not in out


def test_timeout_kills_process(ws):
    started = time.monotonic()
    result = ws.exec(["sleep", "30"], timeout_s=2)
    assert result.timed_out and time.monotonic() - started < 15
    # Anchored, because the timeout wrapper's own command line also contains the words.
    assert ws.exec(["pgrep", "-f", "^sleep 30"]).exit_code == 1


def test_oom_kill_is_not_a_timeout(small_ws):
    started = time.monotonic()
    result = small_ws.exec(["python", "-c", "x = b'x' * (512 * 1024 ** 2)"], timeout_s=60)
    assert result.exit_code != 0 and not result.timed_out and small_ws.new_oom_kills() == "limit"
    assert time.monotonic() - started < 30


def test_exec_passes_stdin_and_caps_output(ws):
    assert ws.exec(["cat"], stdin=b"from stdin").stdout == b"from stdin"
    result = ws.exec(["python", "-c", f"import sys; sys.stdout.write('a' * {container.MAX_EXEC_BYTES + 10})"])
    assert len(result.stdout) == container.MAX_EXEC_BYTES and result.dropped == 10


def wait_done(ws: Workspace, job: str) -> int:
    for _ in range(100):
        if (code := ws.job_done(job)) is not None:
            return code
        time.sleep(0.1)
    raise AssertionError(f"job {job} did not finish")


def test_background_command_with_quotes(ws):
    job = ws.background("echo 'a \"b\"' && echo $HOME")
    assert wait_done(ws, job) == 0
    assert confined_open(ws.root, f".jobs/{job}.log", 1000).decode() == 'a "b"\n/workspace/.home\n'


def test_background_job_writes_log_and_exit(ws):
    job = ws.background("echo working; exit 3")
    assert job.startswith("j")
    assert wait_done(ws, job) == 3
    assert (ws.root / ".jobs" / f"{job}.log").read_text() == "working\n"
    assert ws.background("true") != job


def test_idle_stop_spares_running_background_job(ws):
    run_ok(ws, ["sh", "-c", "echo kept > /workspace/work/earlier.txt"])
    job = ws.background("sleep 5")
    assert ws.busy()
    assert not ws.stop_if_idle(time.monotonic() + 10_000)
    assert ws.running()
    wait_done(ws, job)
    assert not ws.busy()
    assert ws.stop_if_idle(time.monotonic() + 10_000)
    assert not containers(ws.name)
    assert run_ok(ws, ["cat", "/workspace/work/earlier.txt"]) == "kept\n"


def test_stop_if_idle_waits_for_idle_time(ws):
    ws.exec(["true"])
    assert not ws.stop_if_idle(time.monotonic(), idle_s=60)
    assert ws.running()


def test_remove_while_command_runs(ws):
    ws.start()
    worker = threading.Thread(target=ws.exec, args=(["sleep", "60"],), daemon=True)
    worker.start()
    time.sleep(1.5)
    started = time.monotonic()
    ws.remove()
    assert time.monotonic() - started < 15
    assert subprocess.run(["docker", "ps", "-q", "--filter", f"name={ws.name}"], capture_output=True, text=True,
                          check=True).stdout.strip() == ""
    worker.join(15)
    assert not worker.is_alive()
    ws.remove()


def test_remove_stale_only_takes_its_own_label(ws, tmp_path):
    other = Workspace(tmp_path / "other", ws.name + "-other", label="other-" + uuid.uuid4().hex[:8])
    try:
        ws.start()
        other.start()
        assert container.remove_stale(ws.label) == 1
        assert not containers(ws.name)
        assert other.running()
    finally:
        other.remove()


def test_confined_open_refuses_symlink_out(ws):
    run_ok(ws, ["sh", "-c", "ln -s /etc/passwd /workspace/outputs/p && ln -s / /workspace/outputs/d"
                            " && echo real > /workspace/outputs/r.txt"])
    for relative in ("outputs/p", "outputs/d/etc/passwd"):
        with pytest.raises(ToolError, match=rf"^No file at /workspace/{relative}\.$"):
            confined_open(ws.root, relative, 1_000_000)
    with pytest.raises(ToolError, match=r"^No file at /workspace/outputs/missing\.$"):
        confined_open(ws.root, "outputs/missing", 1_000_000)
    assert confined_open(ws.root, "outputs/r.txt", 1_000_000) == b"real\n"


DOCS = """
import docx, openpyxl
d = docx.Document()
d.add_paragraph("Quarterly depot review")
t = d.add_table(rows=2, cols=2)
t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "site", "trucks", "Lyon", "40"
d.save("report.docx")
wb = openpyxl.Workbook()
wb.active.title = "Sites"
wb.active.append(["site", "trucks"])
wb.active.append(["Lyon", 40])
wb.create_sheet("Lanes").append(["lane", "km"])
wb.save("book.xlsx")
"""


def extract(ws: Workspace, path: str) -> dict:
    return json.loads(run_ok(ws, ["python", "-m", "workspace", "extract", path], timeout_s=120))


def test_extract_docx_pdf_xlsx(ws):
    python(ws, DOCS)
    run_ok(ws, ["soffice", "--headless", "--convert-to", "pdf", "report.docx"], timeout_s=120)
    docx_out = extract(ws, "report.docx")
    assert docx_out["kind"] == "docx" and "Quarterly depot review" in docx_out["text"]
    assert "Lyon\t40" in docx_out["text"]
    pdf_out = extract(ws, "/workspace/work/report.pdf")
    assert pdf_out["kind"] == "pdf" and pdf_out["pages"] == 1 and "Quarterly depot review" in pdf_out["text"]
    assert pdf_out["text"].startswith("--- page 1 ---")
    xlsx_out = extract(ws, "book.xlsx")
    assert xlsx_out["kind"] == "xlsx" and [s["name"] for s in xlsx_out["sheets"]] == ["Sites", "Lanes"]
    assert xlsx_out["sheets"][0] == {"name": "Sites", "rows": 2, "columns": 2}
    assert "=== Sites (2 rows, 2 columns) ===" in xlsx_out["text"] and "Lyon\t40" in xlsx_out["text"]


def test_extract_scanned_pdf_note(ws):
    python(ws, "from PIL import Image\nImage.new('RGB', (200, 200), 'white').save("
               "'scan.pdf', save_all=True, append_images=[Image.new('RGB', (200, 200), 'gray')])")
    out = extract(ws, "scan.pdf")
    assert out["text"] == "" and out["pages"] == 2
    assert out["note"] == "This PDF has 2 pages and no text layer; it may be a scan."


def test_preview_pptx_pages(ws):
    python(ws, "from pptx import Presentation\np = Presentation()\n"
               "for i in range(3):\n    p.slides.add_slide(p.slide_layouts[1]).shapes.title.text = f'Slide {i}'\n"
               "p.save('deck.pptx')")
    out = run_ok(ws, ["python", "-m", "workspace", "preview", "deck.pptx", "/workspace/.previews/deck"], timeout_s=180)
    assert json.loads(out) == {"pages": 3, "total": 3}
    assert sorted(p.name for p in (ws.root / ".previews" / "deck").iterdir()) == [
        "page-1.png", "page-2.png", "page-3.png"]


def test_two_previews_at_once(ws):
    python(ws, DOCS)
    results = [None, None]

    def run(i):
        results[i] = ws.exec(["python", "-m", "workspace", "preview", "report.docx", f"/workspace/.previews/r{i}"],
                             timeout_s=180)

    workers = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    for result in results:
        assert result.exit_code == 0, result.stderr.decode()
        assert json.loads(result.stdout) == {"pages": 1, "total": 1}


def test_preview_xlsx_and_csv(ws):
    python(ws, DOCS + "\nopen('t.csv', 'w').write('a,b\\n1,2\\n')")
    out = run_ok(ws, ["python", "-m", "workspace", "preview", "book.xlsx", "/workspace/.previews/book"])
    assert json.loads(out) == {"sheets": 2}
    sheets = json.loads((ws.root / ".previews" / "book" / "sheets.json").read_text())
    assert sheets[0] == {"name": "Sites", "columns": ["site", "trucks"], "rows": [["Lyon", 40]],
                         "sheets_in_book": 2, "total_rows": 1}
    out = run_ok(ws, ["python", "-m", "workspace", "preview", "t.csv", "/workspace/.previews/t"])
    assert json.loads(out) == {"sheets": 1}
    assert json.loads((ws.root / ".previews" / "t" / "sheets.json").read_text()) == [
        {"name": "t", "columns": ["a", "b"], "rows": [["1", "2"]]}]


def test_show_writes_files_and_prints_publish(ws):
    out = python(ws, """
import altair as alt, pandas as pd
from workspace import show
df = pd.DataFrame({"site": ["Lyon", "Nimes"], "trucks": [40, 12], "share": [0.25, None],
                   "day": pd.to_datetime(["2026-01-01", "2026-01-02"]), "open": [True, False]})
show(alt.Chart(df).mark_bar().encode(x="site", y="trucks"), "Trucks by site", caption="Weekly")
show(df, "Site table", name="sites", chosen="open", key="trucks")
""")
    assert 'publish(path="/workspace/outputs/trucks-by-site.vl.json", type="chart", title="Trucks by site", ' \
           'caption="Weekly")' in out
    assert 'publish(path="/workspace/outputs/sites.table.json", type="table"' in out
    assert json.loads((ws.root / "outputs" / "trucks-by-site.vl.json").read_text())["mark"]["type"] == "bar"
    table = json.loads((ws.root / "outputs" / "sites.table.json").read_text())
    assert [(c["name"], c["type"]) for c in table["columns"]] == [
        ("site", "text"), ("trucks", "number"), ("share", "number"), ("day", "date"), ("open", "bool")]
    assert table["total_rows"] == 2 and table["rows"][0][:3] == ["Lyon", 40, 0.25] and table["rows"][1][2] is None
    assert (table["chosen"], table["key"]) == ("open", "trucks")
