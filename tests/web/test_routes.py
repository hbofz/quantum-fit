import asyncio
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fastapi.routing
import pytest
import uvicorn
from claude_agent_sdk import AssistantMessage, TextBlock
from conftest import INIT, WAIT_FOR_INTERRUPT, StubClient, clean_env, delta, interrupted, result
from fastapi.testclient import TestClient

from qfit.agent import container, outputs
from qfit.agent import orchestrator
from qfit.agent.container import ExecResult, Workspace, instance_label
from qfit.agent.events import ORCHESTRATOR, AgentEvent
from qfit.agent.outputs import ArtifactStore
from qfit.cli import main
from qfit.quantum import placement
from qfit.web import app as web_app
from qfit.web import contract
from qfit.web import routes
from qfit.web.app import create_app
from qfit.web.routes import (FILE_CSP, FRAME_CSP, WorkspaceLiveSession, continuation_summary, history,
                             load_samples, seed_workspace)
from qfit.web.guard import DEMO, Settings, SpendLedger, load_settings
from qfit.web.sessions import CONTINUE_HINT, NO_SESSION

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "tests" / "fixtures" / "samples"
PASSCODE = "correct horse battery staple"
SECRET = "ab" * 32
ID = "abcdefghijkl"
GB = 1024**3
TURN = [INIT, result()]
FULL = ("Both sessions on this site are working on a request right now. Return to one of them, or try again once one "
        "has answered.")
PREPARING = "The workspace is still being prepared on this server. Try again in a few minutes."
LOW_MEMORY = "This server is short of memory right now, so a new session cannot start. Try again in a few minutes."
LOW_DISK = "This server is short of disk space, so a new session cannot start. Try again later."
CONTINUES = "This session continues an earlier one"


@pytest.fixture(autouse=True)
def env(monkeypatch, fake_keys):
    clean_env(monkeypatch)
    monkeypatch.chdir(REPO)
    monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.2)
    monkeypatch.setattr(container, "ensure_image", lambda: None)
    monkeypatch.setattr(container, "image_ready", lambda: True)
    monkeypatch.setattr(orchestrator, "image_ready", lambda: True)
    monkeypatch.setattr(container, "remove_stale", lambda label: 0)
    monkeypatch.setattr(routes, "memory_available", lambda: 8 * GB)
    monkeypatch.setattr(routes, "MIN_FREE_DISK_BYTES", 0)  # /tmp may be a small tmpfs
    monkeypatch.setattr(Workspace, "start", lambda self: None)
    monkeypatch.setattr(Workspace, "exec", lambda self, *a, **k: ExecResult(b"", b"", 0, False, 0))
    monkeypatch.setattr(Workspace, "remove", lambda self: None)


def make_app(tmp_path, turns=(), clients=None, **kw):
    clients = [] if clients is None else clients

    def client_factory(options):
        clients.append(StubClient(options, list(turns)))
        return clients[-1]

    async def factory(**k):
        return await WorkspaceLiveSession.start(**k, client_factory=client_factory)

    kw = {"max_jobs": 0, "cap_usd": 100.0, "runs": tmp_path / "runs",
          "dist": tmp_path / "nodist",
          "basemap": tmp_path / "tiles", **kw}
    return create_app(Settings(PASSCODE, SECRET, **kw), session_factory=factory)


@contextmanager
def client_for(app):
    with TestClient(app, base_url="https://testserver") as c:
        assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        yield c


def wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def ready(app):
    wait(lambda: app.state.preparing and app.state.preparing[0].done())


def start(c, app, **body):
    ready(app)
    r = c.post("/api/sessions", json={"mode": "live", **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def session_of(app, sid):
    return app.state.registry.sessions[sid]


def send(c, sid, text="Here", files=()):
    return c.post(f"/api/sessions/{sid}/messages", data={"text": text},
                  files=[("files", (name, body, "application/octet-stream")) for name, body in files] or None)


def write_log(runs, id, events):
    (runs / id).mkdir(parents=True, exist_ok=True)
    (runs / id / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def started(at, **data):
    data = {"mode": "live", "profile": "default", "budget_usd": 6.0, **data}
    return {"type": "session.started", "at": at, "agent": "web", "data": data}


def ev(type, at=1.0, agent="web", **data):
    return {"type": type, "at": at, "agent": agent, "data": data}


def finished_session(runs, id=ID):
    write_log(runs, id, [started(1.0), ev("session.closed", reason="idle")])
    return runs / id


def env_file(tmp_path, monkeypatch, **values):
    for k in list(os.environ):
        if k.startswith("QFIT_"):
            monkeypatch.delenv(k)
    path = tmp_path / "env"
    path.write_text(f"QFIT_PASSCODE={PASSCODE}\nQFIT_SECRET={SECRET}\n"
                    + "".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return path


def test_config_reports_live_and_login(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        assert c.get("/api/config").json() == {"live_enabled": True, "who": "demo", "own_key": False}


def test_settings_defaults_and_overrides(tmp_path, monkeypatch):
    path = env_file(tmp_path, monkeypatch)
    s = load_settings(path)
    assert (s.runs, s.cap_usd, s.max_jobs) == (Path("runs"), 150.0, 50)
    path = env_file(tmp_path, monkeypatch, QFIT_USD="25", QFIT_MAX_JOBS="0")
    s = load_settings(path)
    assert (s.cap_usd, s.max_jobs) == (25.0, 0)
    for name, value in (("QFIT_USD", "-1"), ("QFIT_USD", "lots"),
                        ("QFIT_MAX_JOBS", "2.5"), ("QFIT_MAX_JOBS", "-1")):
        path = env_file(tmp_path, monkeypatch, **{name: value})
        with pytest.raises(RuntimeError) as e:
            load_settings(path)
        said = str(e.value)
        assert said.startswith(name) and str(path) in said and value not in said.replace(str(path), "")
    path = env_file(tmp_path, monkeypatch)
    monkeypatch.setattr(placement, "emu_python", lambda: "/x/python")
    assert load_settings(path).emu_python == "/x/python"
    monkeypatch.setattr(placement, "emu_python", lambda: None)
    assert load_settings(path).emu_python == ""


def test_runs_override(tmp_path, monkeypatch):
    path = env_file(tmp_path, monkeypatch)
    monkeypatch.setenv("QFIT_RUNS", str(tmp_path / "elsewhere"))
    assert load_settings(path).runs == tmp_path / "elsewhere"


def test_ledger_total_is_not_monthly(tmp_path):
    path = tmp_path / "spend.jsonl"
    now = datetime.now(UTC)
    last_month = (now.replace(day=1) - timedelta(days=3)).timestamp()
    path.write_text(json.dumps({"at": last_month, "session": "a", "usd": 90.0}) + "\n"
                    + json.dumps({"at": now.timestamp(), "session": "b", "usd": 2.5}) + "\n"
                    + '{"at": 1, "sess')  # a line cut short when the server stopped mid-write
    total = SpendLedger(path, 100.0)
    assert total.spent() == 92.5 and total.booked("b") == 2.5
    assert not total.can_start(6.0, 2.0)
    assert total.can_start(6.0, 0.0)


def test_third_session_closes_the_longest_waiting_one(tmp_path):
    app = make_app(tmp_path, turns=[TURN])
    with client_for(app) as c:
        first = start(c, app)
        second = start(c, app)
        assert send(c, first).status_code == 202  # answered, so it is now waiting, but more recently than second
        wait(lambda: not session_of(app, first).busy)
        for e in (ev("user.message", 1.0, "user", text="Second"), ev("agent.text", 2.0, ORCHESTRATOR, text="Answer")):
            session_of(app, second).log.append(e)
        third = start(c, app)
        assert session_of(app, second).log.closed and not session_of(app, first).log.closed
        closed = [e for e in session_of(app, second).log.events if e["type"] == "session.closed"]
        assert closed[-1]["data"]["reason"] == "made room"
        # third was never asked anything, so it is not listed; second made room and reads as closed
        assert {h["id"]: h["closed"] for h in c.get("/api/history").json()} == {first: False, second: True}
        start(c, app, continue_from=second)  # its history stays and it can be continued; first is closed for it
        assert session_of(app, first).log.closed


def test_third_session_refused_while_both_are_working(tmp_path):
    app = make_app(tmp_path)
    with client_for(app) as c:
        first = start(c, app)
        second = start(c, app)
        session_of(app, first).busy = session_of(app, second).busy = True  # both mid-turn
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 429 and r.json() == {"detail": FULL, "session": first}
        session_of(app, first).busy = session_of(app, second).busy = False
        start(c, app)


def test_spend_limit_sentence(tmp_path):
    runs = tmp_path / "runs"
    SpendLedger(runs / "spend.jsonl").add("old", 95.5)
    app = make_app(tmp_path)
    with client_for(app) as c:
        ready(app)
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 403
        assert r.json()["detail"] == ("The site's spending limit is reached. Ask for the limit to be raised to start "
                                      "a new session.")


def test_upload_types(tmp_path):
    app = make_app(tmp_path, turns=[TURN])
    with client_for(app) as c:
        sid = start(c, app)
        r = send(c, sid, "Read these", [("brief.pdf", b"%PDF-1.4"), ("notes.docx", b"PK"), ("data.json", b"{}")])
        assert r.status_code == 202, r.text
        wait(lambda: not session_of(app, sid).busy)
        inputs = tmp_path / "runs" / sid / "workspace" / "inputs"
        assert sorted(p.name for p in inputs.iterdir()) == ["brief.pdf", "data.json", "notes.docx"]
        r = send(c, sid, "And this", [("tool.exe", b"MZ")])
        assert r.status_code == 415
        assert r.json()["detail"] == "Only CSV, TSV, TXT, XLSX, PDF, DOCX and JSON files can be attached."


MB = 1 << 20
TOO_LARGE = "Each file can be at most 25 MB."


def test_declared_large_file_starts_no_session(tmp_path, monkeypatch):
    calls = []
    real_start = WorkspaceLiveSession.start.__func__
    monkeypatch.setattr(WorkspaceLiveSession, "start",
                        classmethod(lambda cls, **k: calls.append(1) or real_start(cls, **k)))
    app = make_app(tmp_path)
    with client_for(app) as c:
        ready(app)
        r = c.post("/api/sessions", json={"mode": "live", "files": [{"name": "big.csv", "bytes": 25 * MB + 1}]})
        assert r.status_code == 413 and r.json()["detail"] == TOO_LARGE
        r = c.post("/api/sessions", json={"mode": "live", "files": [{"name": "tool.exe", "bytes": 2}]})
        assert r.status_code == 415
        assert r.json()["detail"] == "Only CSV, TSV, TXT, XLSX, PDF, DOCX and JSON files can be attached."
        r = c.post("/api/sessions", json={"mode": "live", "files": [{"name": "a.csv", "bytes": 1},
                                                                     {"name": "a.csv", "bytes": 1}]})
        assert r.status_code == 400 and r.json()["detail"] == "Two attached files have the same name."
        r = c.post("/api/sessions", json={"mode": "live", "files": [{"name": f"{n}.csv", "bytes": 1} for n in range(6)]})
        assert r.status_code == 400 and r.json()["detail"] == "Attach at most 5 files to one message."
        assert calls == [] and c.get("/api/history").json() == [] and app.state.registry.sessions == {}
        start(c, app, files=[{"name": "exact.csv", "bytes": 25 * MB}])
        assert calls == [1]


@pytest.mark.parametrize("name, body, status", [("big.csv", b"0" * (25 * MB + 1), 413), ("tool.exe", b"MZ", 415)])
def test_refused_first_message_discards_the_session(tmp_path, name, body, status):
    app = make_app(tmp_path, turns=[TURN])
    with client_for(app) as c:
        sid = start(c, app)  # an older tab or a script declares nothing
        r = send(c, sid, "Read this", [(name, body)])
        assert r.status_code == status and r.json()["discarded"] is True
        assert app.state.registry.get(sid, DEMO) is None
        assert not (tmp_path / "runs" / sid).exists()
        assert c.get("/api/history").json() == []
    assert booked(tmp_path, sid) == 0


def test_refused_later_message_keeps_the_session(tmp_path):
    app = make_app(tmp_path, turns=[TURN])
    with client_for(app) as c:
        sid = start(c, app)
        assert send(c, sid).status_code == 202
        wait(lambda: not session_of(app, sid).busy)
        r = send(c, sid, "And this", [("big.csv", b"0" * (25 * MB + 1))])
        assert r.status_code == 413 and "discarded" not in r.json()
        s = app.state.registry.get(sid, DEMO)
        assert s is session_of(app, sid) and not s.log.closed and (tmp_path / "runs" / sid).is_dir()


def test_refused_first_message_keeps_a_continued_session(tmp_path):
    app = make_app(tmp_path, turns=[TURN])
    runs = tmp_path / "runs"
    with client_for(app) as c:
        old = start(c, app)
        assert send(c, old).status_code == 202
        wait(lambda: not session_of(app, old).busy)
        assert c.post(f"/api/sessions/{old}/close").status_code == 204
        new = start(c, app, continue_from=old)
        r = send(c, new, "Read this", [("tool.exe", b"MZ")])
        assert r.status_code == 415 and "discarded" not in r.json()
        s = app.state.registry.get(new, DEMO)
        assert s is session_of(app, new) and not s.log.closed and (runs / new / "events.jsonl").is_file()


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


def seeded_store(runs):
    finished_session(runs)
    store = ArtifactStore(runs / ID / "artifacts", f"/api/sessions/{ID}/artifacts")
    chart = store.add("Cost by depot", "chart", "vega-lite", "", b'{"mark": "bar"}', "json",
                      "/workspace/outputs/c.json", None)
    page = store.add("Depot plan", "html", "html", "", b"<script>document.title = 1</script>", "html",
                     "/workspace/outputs/p.html", None)
    report = store.add("Board report", "file", "pdf", "", b"%PDF-1.4", "pdf", "/workspace/outputs/r.pdf",
                       {"pages": 2})
    for n in (1, 2):
        store.page_path(report, n).write_bytes(PNG)
    book = store.add("Workbook", "file", "xlsx", "", b"PK", "xlsx", "/workspace/outputs/w.xlsx", {"sheets": True})
    store.sheets_path(book).write_text('[{"name": "Sheet1", "rows": []}]')
    return chart, page, report, book


def test_artifact_routes(tmp_path):
    chart, page, report, book = seeded_store(tmp_path / "runs")
    base = f"/api/sessions/{ID}/artifacts"
    with client_for(make_app(tmp_path)) as c:
        listed = c.get(base).json()
        assert [a["id"] for a in listed] == [chart.id, page.id, report.id, book.id]
        assert listed[2]["previews"] == {"pages": [f"{base}/{report.id}/pages/1", f"{base}/{report.id}/pages/2"]}
        r = c.get(f"{base}/{chart.id}")
        assert r.status_code == 200 and r.content == b'{"mark": "bar"}'
        assert r.headers["content-type"] == "application/json"
        assert r.headers["content-security-policy"] == FILE_CSP and r.headers["x-content-type-options"] == "nosniff"
        assert "content-disposition" not in r.headers
        r = c.get(f"{base}/{chart.id}?download=1")
        assert r.headers["content-disposition"] == 'attachment; filename="Cost by depot.json"'
        r = c.get(f"{base}/{page.id}")  # html never renders outside the frame
        assert not r.headers["content-type"].startswith("text/html")
        assert r.headers["content-disposition"].startswith("attachment;")
        r = c.get(f"{base}/{page.id}/frame")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        csp = r.headers["content-security-policy"]
        assert csp == FRAME_CSP and csp != web_app.CSP
        for part in ("sandbox allow-scripts", "form-action 'none'", "base-uri 'none'", "connect-src 'none'"):
            assert part in csp
        assert c.get(f"{base}/{chart.id}/frame").status_code == 404
        for n in (1, 2):
            r = c.get(f"{base}/{report.id}/pages/{n}")
            assert r.content == PNG and r.headers["content-type"] == "image/png"
            assert r.headers["content-security-policy"] == FILE_CSP
        assert c.get(f"{base}/{report.id}/pages/3").status_code == 404
        assert c.get(f"{base}/{chart.id}/pages/1").status_code == 404
        r = c.get(f"{base}/{book.id}/sheets")
        assert r.json() == [{"name": "Sheet1", "rows": []}] and r.headers["content-security-policy"] == FILE_CSP
        assert c.get(f"{base}/{report.id}/sheets").status_code == 404
        assert c.get(f"{base}/a99").status_code == 404
        r = c.get("/api/sessions/zzzzzzzzzzzz/artifacts")
        assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}


def test_app_csp_has_frame_src(tmp_path):
    assert "frame-src 'self'" in web_app.CSP and "frame-ancestors 'none'" in web_app.CSP
    with client_for(make_app(tmp_path)) as c:
        assert c.get("/healthz").headers["content-security-policy"] == web_app.CSP
        assert c.get("/api/history").headers["content-security-policy"] == web_app.CSP


def test_files_route_lists_downloads_and_skips_symlinks(tmp_path):
    ws = finished_session(tmp_path / "runs") / "workspace"
    host = tmp_path / "host.txt"
    host.write_text("host secret")
    for area in ("inputs", "outputs/sub", "work"):
        (ws / area).mkdir(parents=True)
    (ws / "inputs" / "shops.csv").write_text("a,b\n")
    (ws / "outputs" / "sub" / "plan.csv").write_text("depot\nAnnecy\n")
    (ws / "work" / "solve.py").write_text("print(1)\n")
    (ws / "outputs" / "leak.txt").symlink_to(host)
    (ws / "work" / "hostdir").symlink_to(tmp_path)
    base = f"/api/sessions/{ID}/files"
    with client_for(make_app(tmp_path)) as c:
        assert c.get(base).json() == {"inputs": [{"name": "shops.csv", "bytes": 4}],
                                      "outputs": [{"path": "sub/plan.csv", "bytes": 13}],
                                      "work": [{"path": "solve.py", "bytes": 9}]}
        r = c.get(f"{base}/outputs/sub/plan.csv")
        assert r.content == b"depot\nAnnecy\n" and r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"] == 'attachment; filename="plan.csv"'
        for path in ("outputs/leak.txt", "work/hostdir/host.txt", "reference/x.md", "inputs/..%2F..%2Fevents.jsonl"):
            assert c.get(f"{base}/{path}").status_code == 404, path
        (ws / "outputs" / "sub" / "plan.csv").unlink()
        (ws / "outputs" / "sub").rmdir()
        (ws / "outputs" / "leak.txt").unlink()
        (ws / "outputs").rmdir()
        (ws / "outputs").symlink_to("/")
        assert c.get(base).json()["outputs"] == []
        assert c.get(f"{base}/outputs/etc/hostname").status_code == 404
        assert c.get(f"{base}/outputs/proc/self/environ").status_code == 404


def test_input_preview_route_in_ended_session(tmp_path):
    inputs = finished_session(tmp_path / "runs") / "workspace" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "candidate towns #1.csv").write_text("town,lat\nDerby,52.9\n")
    (inputs / "r.pdf").write_bytes(b"%PDF-1.4 x")
    base = f"/api/sessions/{ID}"
    with client_for(make_app(tmp_path)) as c:
        r = c.get(f"{base}/inputs/candidate%20towns%20%231.csv/preview")
        assert r.status_code == 200
        got = r.json()
        assert got["format"] == "csv" and got["bytes"] == 20
        assert got["downloadUrl"] == f"{base}/files/inputs/candidate%20towns%20%231.csv"
        sheet, = c.get(got["previews"]["sheets"]).json()
        assert sheet["rows"] == [["Derby", "52.9"]]
        assert c.get(got["downloadUrl"]).content == b"town,lat\nDerby,52.9\n"
        # an ended session starts no container, so a PDF has no preview
        assert c.get(f"{base}/inputs/r.pdf/preview").json()["previews"] is None


def test_input_preview_route_refuses_paths(tmp_path):
    ws = finished_session(tmp_path / "runs") / "workspace"
    (ws / "inputs").mkdir(parents=True)
    (ws / "inputs" / ".hidden.csv").write_text("a\n")
    base = f"/api/sessions/{ID}/inputs"
    with client_for(make_app(tmp_path)) as c:
        for name in ("..%2Fevents.jsonl", ".hidden.csv", "missing.csv"):
            assert c.get(f"{base}/{name}/preview").status_code == 404, name
        assert c.get("/api/sessions/nope/inputs/a.csv/preview").status_code == 404


def test_preview_part_route_refuses_bad_key_and_part(tmp_path):
    folder = finished_session(tmp_path / "runs") / "input-previews" / "0123456789ab"
    folder.mkdir(parents=True)
    (folder / "text.txt").write_text("hello")
    (folder / "meta.json").write_text("{}")
    base = f"/api/sessions/{ID}/previews"
    with client_for(make_app(tmp_path)) as c:
        r = c.get(f"{base}/0123456789ab/text.txt")
        assert r.text == "hello" and r.headers["content-type"] == "text/plain; charset=utf-8"
        assert r.headers["content-security-policy"] == routes.FILE_CSP
        for path in ("0123456789ab/meta.json", "0123456789AB/text.txt", "..%2F..%2Fevents.jsonl/text.txt",
                     "0123456789ab/page-7.png", "0123456789ab/sheets.json"):
            assert c.get(f"{base}/{path}").status_code == 404, path


NO_RECORD = "There is no quantum run record by that id."
RESULT = {"job_id": "q1", "backend": "local", "emulator": "QuTiP exact", "atoms": 1, "shots": 100,
          "timings": {"queued_s": 0.0, "ran_s": 1.0, "seconds": 1.2}, "replayed": False, "facts": {"statements": []},
          "counts": {"1": 100}, "record": {"items": [{"atom": 0, "id": "a", "label": "A", "weight": None}]}}


def quantum_folder(tmp_path):
    q = finished_session(tmp_path / "runs") / "workspace" / "quantum"
    q.mkdir(parents=True)
    return q


def test_record_route(tmp_path):
    q = quantum_folder(tmp_path)
    (q / "q1.json").write_text(json.dumps(RESULT))
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(RESULT))
    (q / "q4.json").symlink_to(outside)
    base = f"/api/sessions/{ID}/quantum"
    with client_for(make_app(tmp_path)) as c:
        r = c.get(f"{base}/q1")
        assert r.status_code == 200 and r.json()["record"]["items"] == RESULT["record"]["items"]
        assert "counts" not in r.json() and r.json()["job_id"] == "q1"
        for job_id in ("q2", "q1.json", "q4", "q1234567"):
            r = c.get(f"{base}/{job_id}")
            assert r.status_code == 404 and r.json()["detail"] == NO_RECORD, job_id
        assert c.get(f"{base}/..%2Fq1").status_code == 404
        r = c.get("/api/sessions/zzzzzzzzzzzz/quantum/q1")
        assert r.status_code == 404 and r.json()["detail"] == NO_SESSION
        real = tmp_path / "real"
        q.rename(real)  # a real folder holding q1.json, reached through a symlink
        q.symlink_to(real)
        assert c.get(f"{base}/q1").status_code == 404


def test_record_route_404_without_record(tmp_path):
    q = quantum_folder(tmp_path)
    (q / "q3.json").write_text(json.dumps({k: v for k, v in RESULT.items() if k != "record"}))
    (q / "q5.json").write_text("not json")
    (q / "q6.json").write_text("[1, 2]")
    with client_for(make_app(tmp_path)) as c:
        for job_id in ("q3", "q5", "q6"):
            r = c.get(f"/api/sessions/{ID}/quantum/{job_id}")
            assert r.status_code == 404 and r.json()["detail"] == NO_RECORD, job_id


def test_history_newest_first_and_sessions_only(tmp_path):
    runs = tmp_path / "runs"
    long = "Plan the depots for our forty shops in the Alps so that no shop waits more than a day for a delivery."
    write_log(runs, "aaaaaaaaaaaa", [started(100.0), ev("user.message", 101.0, "user", text=long, files=[]),
                                     ev("output", 102.0, ORCHESTRATOR, title="Map"),
                                     ev("output", 103.0, ORCHESTRATOR, title="Map"),
                                     ev("session.closed", 104.0, reason="idle")])
    write_log(runs, "bbbbbbbbbbbb", [started(200.0)])
    write_log(runs, "cccccccccccc", [ev("user.message", 301.0, "user", text="Hubs")])
    got = history(runs)
    assert got == [{"id": "bbbbbbbbbbbb", "owner": "demo", "title": "Untitled session", "started_at": 200.0,
                    "closed": False, "outputs": 0, "verdict": None, "replied": False, "asked": False, "run": None},
                   {"id": "aaaaaaaaaaaa", "owner": "demo", "title": long[:long.index(" a day")] + "\u2026",
                    "started_at": 100.0, "closed": True, "outputs": 1, "verdict": None, "replied": False,
                    "asked": True, "run": None}]


def replied(runs, id, at, *more):
    write_log(runs, id, [started(at), ev("user.message", at + 1, "user", text=f"Question {id}"),
                         ev("agent.text", at + 2, ORCHESTRATOR, text="An answer"), *more,
                         ev("session.closed", at + 9, reason="idle")])


def test_history_lists_sessions_with_a_reply_or_live(tmp_path):
    runs = tmp_path / "runs"
    replied(runs, "aaaaaaaaaaaa", 100.0)
    write_log(runs, "bbbbbbbbbbbb", [started(200.0), ev("user.message", 201.0, "user", text="Unanswered"),
                                     ev("agent.text", 202.0, ORCHESTRATOR, text="", error="It broke"),
                                     ev("agent.text", 203.0, "verifier", text="A helper spoke"),
                                     ev("session.closed", 204.0, reason="idle")])
    write_log(runs, "cccccccccccc", [started(300.0), ev("session.closed", 301.0, reason="idle")])
    app = make_app(tmp_path)
    with client_for(app) as c:
        assert [h["id"] for h in c.get("/api/history").json()] == ["aaaaaaaaaaaa"]
        sid = start(c, app)
        session_of(app, sid).log.append(ev("user.message", 400.0, "user", text="Still thinking"))
        got = c.get("/api/history").json()
        assert [h["id"] for h in got] == [sid, "aaaaaaaaaaaa"]
        assert "replied" not in got[0] and "asked" not in got[0]


def test_history_carries_verdict_status_and_run(tmp_path):
    runs = tmp_path / "runs"
    replied(runs, "aaaaaaaaaaaa", 100.0, ev("fit", 103.0, ORCHESTRATOR, verdict="fits"),
            ev("fit", 104.0, ORCHESTRATOR, verdict="partly_fits"),
            ev("quantum.job", 105.0, ORCHESTRATOR, job_id="q1", state="running"))
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        log = session_of(app, sid).log
        for e in (ev("user.message", 1.0, "user", text="Go"),
                  ev("quantum.job", 2.0, ORCHESTRATOR, job_id="q1", state="queued"),
                  ev("quantum.job", 3.0, ORCHESTRATOR, job_id="q2", state="queued"),
                  ev("quantum.job", 4.0, ORCHESTRATOR, job_id="q1", state="done")):
            log.append(e)
        session_of(app, sid).busy = True
        got = {h["id"]: h for h in c.get("/api/history").json()}
        assert got[sid]["status"] == "running" and got[sid]["run"] == 2 and got[sid]["verdict"] is None
        old = got["aaaaaaaaaaaa"]
        assert old["verdict"] == "partly_fits" and old["status"] == "ended" and old["run"] is None
        assert old["closed"] is True
        session_of(app, sid).busy = False  # q2 still queued, so the session still runs
        assert {h["id"]: h for h in c.get("/api/history").json()}[sid]["status"] == "running"
        log.append(ev("quantum.job", 5.0, ORCHESTRATOR, job_id="q2", state="done"))
        got = {h["id"]: h for h in c.get("/api/history").json()}[sid]
        assert got["status"] == "open" and got["run"] is None


def test_history_pages(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    ids = [f"{n:012d}" for n in range(25)]
    for n, id in enumerate(ids):
        replied(runs, id, 100.0 * (n + 1))
    with client_for(make_app(tmp_path)) as c:
        first = c.get("/api/history?offset=0&limit=20").json()
        assert [h["id"] for h in first] == ids[::-1][:20]
        assert [h["id"] for h in c.get("/api/history?offset=20&limit=20").json()] == ids[::-1][20:]
        assert len(c.get("/api/history").json()) == 20
        assert len(c.get("/api/history?limit=500").json()) == 25
        monkeypatch.setattr(routes, "HISTORY_MAX", 10)
        assert len(c.get("/api/history?limit=500").json()) == 10
        assert [h["id"] for h in c.get("/api/history?offset=10&limit=500").json()] == ids[::-1][10:20]
        assert len(c.get("/api/history?limit=0").json()) == 1


def test_history_reads_a_log_again_only_once_it_changes(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    replied(runs, "aaaaaaaaaaaa", 100.0)
    replied(runs, "bbbbbbbbbbbb", 200.0)
    loaded = []
    real = routes.EventLog.load
    counted = staticmethod(lambda path: loaded.append(path.parent.name) or real(path))
    monkeypatch.setattr(routes.EventLog, "load", counted)
    first = history(runs)
    assert sorted(loaded) == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]
    first[0]["title"] = "changed by a caller"
    loaded.clear()
    assert history(runs)[0]["title"] == "Question bbbbbbbbbbbb" and loaded == []
    with open(runs / "aaaaaaaaaaaa" / "events.jsonl", "a") as f:
        f.write(json.dumps(ev("fit", 300.0, ORCHESTRATOR, verdict="fits")) + "\n")
    got = {h["id"]: h for h in history(runs)}
    assert loaded == ["aaaaaaaaaaaa"] and got["aaaaaaaaaaaa"]["verdict"] == "fits"


def test_history_titles_end_on_a_whole_word():
    from qfit.web.routes import short_title

    said = ("Tomorrow our four satellites have thirty possible downlink passes over three ground stations, and more.")
    assert short_title(said) == "Tomorrow our four satellites have thirty possible downlink passes over three\u2026"
    stocks = "These are ten stocks with illustrative expected annual returns and volatilities, and two pairs"
    assert short_title(stocks) == "These are ten stocks with illustrative expected annual returns and volatilities\u2026"
    assert short_title("  Site   depots\n") == "Site depots"
    assert short_title("x" * 90) == "x" * 80 + "\u2026"


def stream_to_end(c, sid):
    events = []
    with c.stream("GET", f"/api/sessions/{sid}/events") as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def test_finished_session_reopens_read_only(tmp_path):
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        a = s.store.add("Cost by depot", "chart", "vega-lite", "", b'{"mark": "bar"}', "json",
                        "/workspace/outputs/c.json", None)
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        for _ in range(2):  # closed while still held, then read back from disk as after a restart
            assert stream_to_end(c, sid)[-1]["type"] == "session.closed"
            assert send(c, sid).status_code == 410
            assert c.get(f"/api/sessions/{sid}/artifacts/{a.id}").content == b'{"mark": "bar"}'
            app.state.registry.sessions.pop(sid, None)


def test_continue_seeds_workspace_and_summary(tmp_path):
    clients = []
    turns = [[INIT, AssistantMessage([TextBlock("We need twelve trucks.")], "m"), result()]]
    app = make_app(tmp_path, turns=turns, clients=clients)
    runs = tmp_path / "runs"
    with client_for(app) as c:
        old = start(c, app)
        assert send(c, old, "Size the fleet.").status_code == 202
        wait(lambda: not session_of(app, old).busy)
        (runs / old / "workspace" / "outputs" / "fleet.csv").write_text("trucks\n12\n")
        r = c.post("/api/sessions", json={"mode": "live", "continue_from": old})  # still running
        assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}
        assert c.post(f"/api/sessions/{old}/close").status_code == 204
        assert c.post("/api/sessions", json={"mode": "live", "continue_from": "zzzzzzzzzzzz"}).status_code == 404
        new = start(c, app, continue_from=old)
        assert (runs / new / "workspace" / "outputs" / "fleet.csv").read_text() == "trucks\n12\n"
        assert session_of(app, new).log.events[0]["data"]["continued_from"] == old
        assert send(c, new, "Now cost it.").status_code == 202
        wait(lambda: not session_of(app, new).busy)
    query = clients[-1].queries[0]
    assert query.startswith(CONTINUES)
    assert "Size the fleet." in query and "We need twelve trucks." in query and "Now cost it." in query


def test_continuation_summary_keeps_the_latest_text():
    events = [ev("user.message", text="first question"), ev("agent.text", agent=ORCHESTRATOR, text="early"),
              ev("agent.text", agent=ORCHESTRATOR, text="first answer"), ev("agent.text", agent="verifier", text="no"),
              ev("output", agent=ORCHESTRATOR, title="Map"), ev("user.message", text="second question"),
              ev("fit", agent=ORCHESTRATOR, sentence="Part of this fits.")]
    text = continuation_summary(events)
    assert "first answer" in text and "early" not in text and "no" not in text.split()
    assert text.endswith("Published outputs: Map.\n\nQuantum fit: Part of this fits.")
    assert continuation_summary(events, limit=40) == text[-40:]


def test_continue_does_not_follow_symlinks(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    (host / "secret.txt").write_text("host secret")
    (host / "marker.txt").write_text("marker")
    runs = tmp_path / "runs"
    linked = finished_session(runs, "linkedfile01") / "workspace"
    (linked / "outputs").mkdir(parents=True)
    (linked / "outputs" / "leak.txt").symlink_to(host / "secret.txt")
    (linked / "outputs" / "plan.csv").write_text("depot\n")
    swapped = finished_session(runs, "swappedarea1") / "workspace"
    swapped.mkdir()
    (swapped / "outputs").symlink_to(host)
    app = make_app(tmp_path)
    with client_for(app) as c:
        first = start(c, app, continue_from="linkedfile01")
        second = start(c, app, continue_from="swappedarea1")
    copied = runs / first / "workspace" / "outputs"
    assert (copied / "leak.txt").is_symlink() and (copied / "plan.csv").read_text() == "depot\n"
    for dirpath, _, names in os.walk(runs / first):
        for name in names:
            path = Path(dirpath) / name
            assert path.is_symlink() or "host secret" not in path.read_text(errors="replace")
    assert not (runs / second / "workspace" / "outputs").is_symlink()
    assert all("marker.txt" not in names for _, _, names in os.walk(runs / second))
    seed_workspace(swapped, tmp_path / "direct")  # the area is skipped, so nothing is made
    assert not (tmp_path / "direct" / "outputs").exists()


def sweep(c, app, now):
    c.portal.call(app.state.registry.sweep, now)


def test_idle_close_after_45_minutes(tmp_path):
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        s.last_activity = 1000.0
        sweep(c, app, 1000.0 + 2699)
        assert not s.log.closed
        sweep(c, app, 1000.0 + 2701)
        assert s.log.events[-1]["data"] == {"reason": "idle"}


def test_busy_session_is_never_idle(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        stops = []
        monkeypatch.setattr(s._eng.workspace, "stop_if_idle", lambda now: stops.append(now))
        s.busy, s.last_activity = True, 1000.0
        sweep(c, app, 1000.0 + 10_000)
        assert not s.log.closed and stops == []
        s.busy = False
        sweep(c, app, 1000.0 + 10_001)
        assert stops == [1000.0 + 10_001]


def test_tick_stops_idle_container(tmp_path, monkeypatch):
    removed = []
    monkeypatch.setattr(Workspace, "remove", lambda self: removed.append(self.name))
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        s._eng.workspace.last_used = 0.0
        c.portal.call(s.tick, container.IDLE_S - 1)
        assert removed == []
        c.portal.call(s.tick, container.IDLE_S + 1)
        assert removed == [f"qfit-ws-{sid}"]


def test_low_memory_refuses_start(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "memory_available", lambda: 1 * GB)
    app = make_app(tmp_path)
    with client_for(app) as c:
        ready(app)
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 503 and r.json() == {"detail": LOW_MEMORY}


def test_low_disk_refuses_start(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "MIN_FREE_DISK_BYTES", 1 << 62)
    app = make_app(tmp_path)
    with client_for(app) as c:
        ready(app)
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 503 and r.json() == {"detail": LOW_DISK}


def test_image_not_ready_refuses_start(tmp_path, monkeypatch):
    built = threading.Event()
    monkeypatch.setattr(container, "ensure_image", built.wait)
    app = make_app(tmp_path)
    with client_for(app) as c:
        try:
            r = c.post("/api/sessions", json={"mode": "live"})
            assert r.status_code == 503 and r.json() == {"detail": PREPARING}
        finally:
            built.set()
        start(c, app)


def test_live_off_refuses_a_new_session(tmp_path):
    app = make_app(tmp_path, live=False)
    with client_for(app) as c:
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 403 and r.json() == {"detail": "Live sessions are turned off on this server."}
        assert c.get("/api/config").json() == {"live_enabled": False, "who": "demo", "own_key": False}
        assert app.state.preparing == []


def test_samples_route(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "SAMPLES_DIR", SAMPLES)
    assert load_samples(tmp_path / "none") == []
    with client_for(make_app(tmp_path)) as c:
        listed = c.get("/api/samples").json()
        assert listed == [{"id": "demo", "title": "Depot siting for a regional distributor",
                           "prompt": listed[0]["prompt"], "files": ["data.csv"]}]
        assert listed[0]["prompt"].startswith("We deliver to the shops")
        r = c.get("/api/samples/demo/data.csv")
        assert r.content == (SAMPLES / "demo" / "data.csv").read_bytes()
        assert r.headers["content-disposition"] == 'attachment; filename="data.csv"'
        for path in ("demo/sample.toml", "demo/missing.csv", "other/data.csv", "demo/..%2Fdemo%2Fdata.csv"):
            assert c.get(f"/api/samples/{path}").status_code == 404, path


def test_sample_without_its_data_is_left_out(tmp_path):
    for sample, files in (("filled", ["data.csv"]), ("fetched", [])):  # fetched: its data comes from a script
        (tmp_path / sample).mkdir()
        (tmp_path / sample / "sample.toml").write_text('title = "T"\nprompt = "P"\n')
        for name in files:
            (tmp_path / sample / name).write_text("x\n")
    assert [s["id"] for s in load_samples(tmp_path)] == ["filled"]


def test_lifespan_removes_stale_containers(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(container, "remove_stale", lambda label: calls.append(label) or 0)
    app = make_app(tmp_path)
    with client_for(app):
        pass
    assert calls == [instance_label(tmp_path / "runs")]
    with client_for(make_app(tmp_path, live=False)):
        pass
    assert len(calls) == 1


def test_cli_serve(monkeypatch):
    monkeypatch.setattr(os, "environ", {k: v for k, v in os.environ.items() if not k.startswith("QFIT_")})
    os.environ.update(QFIT_PASSCODE=PASSCODE, QFIT_SECRET=SECRET, QFIT_KEY_CODE="access-code-1234")
    monkeypatch.setattr(placement, "emu_python", lambda: None)
    served = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: served.append((app, kw)))
    main(["web", "serve", "--port", "8471"])
    assert not {"QFIT_PASSCODE", "QFIT_SECRET", "QFIT_KEY_CODE"} & set(os.environ)
    os.environ.update(QFIT_PASSCODE=PASSCODE, QFIT_SECRET=SECRET)
    main(["web", "serve", "--port", "8471", "--host", "::1"])
    (app, kw), (app6, _) = served
    s = app.state.settings
    assert (s.runs, kw["port"], s.self_url) == (Path("runs"), 8471, "http://127.0.0.1:8471")
    assert app6.state.settings.self_url == "http://[::1]:8471"


def test_contract_accepts_session_events(tmp_path):
    turns = [[INIT, AssistantMessage([TextBlock("Here is the plan.")], "m"), result()]]
    app = make_app(tmp_path, turns=turns)
    with client_for(app) as c:
        sid = start(c, app)
        assert send(c, sid, "Plan the depots.").status_code == 202
        s = session_of(app, sid)
        wait(lambda: not s.busy)
        a = s.store.add("Cost by depot", "chart", "vega-lite", "", b'{"mark": "bar"}', "json",
                        "/workspace/outputs/c.json", None)

        def emit_events():
            s._on_event(AgentEvent("output", time.time(), ORCHESTRATOR, s.store.event_data(a)))
            outputs.record_fit(s._on_event, "partly_fits", "depot choice", ["The rest is routing."],
                               "Part of this problem fits a neutral-atom machine.")
            s._on_event(AgentEvent("quantum.job", time.time(), ORCHESTRATOR, {
                "job_id": "q1", "state": "done", "backend": "local", "emulator": "QuTiP exact", "atoms": 6,
                "shots": 500, "weights_used": True, "elapsed_s": 4.2, "expected_s": [3, 90], "replayed": False}))

        c.portal.call(emit_events)
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
    events = s.log.events
    assert {"output", "fit", "quantum.job"} <= {e["type"] for e in events}
    assert contract.check(events) == []
    broken = [{**e, "data": {k: v for k, v in e["data"].items() if k != "previews"}} if e["type"] == "output" else e
              for e in events]
    assert contract.check(broken) == [f"line {[e['type'] for e in events].index('output') + 1} (output): output is "
                                      "missing previews"]


def test_continue_skips_special_files(tmp_path):
    ws = finished_session(tmp_path / "runs", "withfifo0001") / "workspace"
    (ws / "outputs" / "deep").mkdir(parents=True)
    os.mkfifo(ws / "outputs" / "pipe")
    os.mkfifo(ws / "outputs" / "deep" / "pipe")
    (ws / "outputs" / "deep" / "plan.csv").write_text("depot\n")
    app = make_app(tmp_path)
    with client_for(app) as c:
        new = start(c, app, continue_from="withfifo0001")  # the copy never opens a FIFO, so this cannot hang
    outputs = tmp_path / "runs" / new / "workspace" / "outputs"
    assert (outputs / "deep" / "plan.csv").read_text() == "depot\n"
    assert not os.path.lexists(outputs / "pipe") and not os.path.lexists(outputs / "deep" / "pipe")


def test_ended_sentences_point_to_continue(tmp_path):
    hint = "Choose Continue in a new session to carry on from it."
    # the sentence names the button the page shows
    copy = (Path(__file__).parents[2] / "web" / "src" / "copy.ts").read_text(encoding="utf-8")
    assert 'CONTINUE_IN_NEW: "Continue in a new session"' in copy and CONTINUE_HINT == hint
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        s.cost_usd = s.budget_usd
        r = send(c, sid)
        assert r.status_code == 410 and r.json()["detail"] == f"This session reached its spending limit of $6.00. {hint}"
        s.cost_usd, s._ended = 0.0, "error"
        assert send(c, sid).json()["detail"] == f"This session has ended (error). {hint}"
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        app.state.registry.sessions.pop(sid)
        r = send(c, sid)
        assert r.status_code == 410 and r.json()["detail"] == f"This session has ended. {hint}"


async def follow_log(log, got):
    async for i, e in log.follow(0):
        got.append((i, e))


def deltas_seen(got):
    return [e for i, e in got if i is None]


async def test_deltas_are_coalesced_and_flushed_before_the_next_event(tmp_path):
    s = WorkspaceLiveSession(ID, tmp_path / "runs", lambda *a: None, None)
    got = []
    task = asyncio.create_task(follow_log(s.log, got))
    await asyncio.sleep(0)
    for _ in range(100):
        s._on_event(AgentEvent("agent.delta", 1.0, ORCHESTRATOR, {"text": "x", "index": 0, "offset": 0}))
    s._on_event(AgentEvent("agent.text", 1.0, ORCHESTRATOR, {"text": "x" * 100}))
    await asyncio.sleep(0.2)
    s.log.close()
    await task
    deltas = deltas_seen(got)
    assert 1 <= len(deltas) <= 3 and "".join(d["data"]["text"] for d in deltas) == "x" * 100
    text_at = next(n for n, (i, e) in enumerate(got) if e["type"] == "agent.text")
    assert all(i is not None for i, _ in got[text_at:])
    assert "agent.delta" not in (tmp_path / "runs" / ID / "events.jsonl").read_text()


async def test_coalesced_delta_flushes_on_its_own(tmp_path):
    s = WorkspaceLiveSession(ID, tmp_path / "runs", lambda *a: None, None)
    got = []
    task = asyncio.create_task(follow_log(s.log, got))
    await asyncio.sleep(0)
    for n in range(5):
        s._on_event(AgentEvent("agent.delta", 1.0, ORCHESTRATOR, {"text": "x", "index": 0, "offset": n}))
    await asyncio.sleep(0.2)
    [d] = deltas_seen(got)
    assert d["data"] == {"text": "xxxxx", "index": 0, "offset": 0}
    s.log.close()
    await task


def test_stream_sends_deltas_without_id(tmp_path):
    turns = [[INIT, delta("Hello "), delta("world"), AssistantMessage([TextBlock("Hello world")], "m"), result()]]
    app = make_app(tmp_path, turns=turns)
    with client_for(app) as c:
        sid = start(c, app)
        lines = []
        with c.stream("GET", f"/api/sessions/{sid}/events") as r:
            for line in r.iter_lines():
                lines.append(line)
                if '"session.started"' in line:
                    assert send(c, sid, "Say hello.").status_code == 202
                elif '"session.finished"' in line:
                    assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        blocks = [b for b in "\n".join(lines).split("\n\n") if "data: " in b]
        deltas = []
        for b in blocks:
            data = json.loads(next(x for x in b.splitlines() if x.startswith("data: "))[6:])
            has_id = any(x.startswith("id: ") for x in b.splitlines())
            if data["type"] == "agent.delta":
                assert not has_id
                deltas.append(data["data"]["text"])
            else:
                assert has_id, b
        assert "".join(deltas) == "Hello world"
        assert "agent.delta" not in json.dumps(stream_to_end(c, sid))


NOT_WORKING = "The agent is not working right now."


def stop(c, sid):
    return c.post(f"/api/sessions/{sid}/stop")


def booked(tmp_path, sid):
    return SpendLedger(tmp_path / "runs" / "spend.jsonl", 100.0).booked(sid)


def finished_turns(s):
    return [e for e in s.log.events if e["type"] in ("session.finished", "session.error")]


def test_stop_route_stops_the_turn(tmp_path):
    clients = []
    turns = [[INIT, WAIT_FOR_INTERRUPT, interrupted(cost=0.07)], [result(cost=0.12)]]
    app = make_app(tmp_path, turns=turns, clients=clients)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        assert send(c, sid, "Go").status_code == 202
        wait(lambda: clients and clients[0].waiting)
        assert stop(c, sid).status_code == 202
        wait(lambda: not s.busy)
        assert [e["data"] for e in finished_turns(s)] == [{"stopped": True}]
        assert booked(tmp_path, sid) == pytest.approx(0.07)
        assert send(c, sid, "Again").status_code == 202
        wait(lambda: not s.busy)
        assert [e["data"] for e in finished_turns(s)] == [{"stopped": True}, {}]
        assert booked(tmp_path, sid) == pytest.approx(0.12)
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        events = stream_to_end(c, sid)
    assert any(e["type"] == "session.finished" and e["data"] == {"stopped": True} for e in events)
    assert contract.check(events) == []


def test_stop_when_idle_is_refused(tmp_path):
    app = make_app(tmp_path)
    with client_for(app) as c:
        sid = start(c, app)
        r = stop(c, sid)
        assert r.status_code == 409 and r.json()["detail"] == NOT_WORKING


def test_second_stop_after_the_turn_ended_is_refused(tmp_path):
    clients = []
    app = make_app(tmp_path, turns=[[INIT, WAIT_FOR_INTERRUPT, interrupted()]], clients=clients)
    with client_for(app) as c:
        sid = start(c, app)
        assert send(c, sid).status_code == 202
        wait(lambda: clients and clients[0].waiting)
        assert stop(c, sid).status_code == 202
        wait(lambda: not session_of(app, sid).busy)
        r = stop(c, sid)
        assert r.status_code == 409 and r.json()["detail"] == NOT_WORKING
        assert clients[0].interrupts == 1


def test_stopped_turn_without_cost_keeps_last_total(tmp_path):
    clients = []
    turns = [[INIT, result(cost=0.05)], [WAIT_FOR_INTERRUPT, interrupted(cost=None)]]
    app = make_app(tmp_path, turns=turns, clients=clients)
    with client_for(app) as c:
        sid = start(c, app)
        s = session_of(app, sid)
        assert send(c, sid).status_code == 202
        wait(lambda: not s.busy)
        assert send(c, sid).status_code == 202
        wait(lambda: clients[0].waiting)
        assert stop(c, sid).status_code == 202
        wait(lambda: not s.busy)
        assert finished_turns(s)[-1]["data"] == {"stopped": True} and not s.ended
        assert booked(tmp_path, sid) == pytest.approx(0.05)


def test_stop_on_a_finished_session_is_refused(tmp_path):
    finished_session(tmp_path / "runs")
    with client_for(make_app(tmp_path)) as c:
        r = stop(c, ID)
        assert r.status_code == 409 and r.json()["detail"] == NOT_WORKING
        assert stop(c, "unknownid123").status_code == 404


def test_pages_carry_the_site_title(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><head><title>Client</title></head><body></body></html>")
    (dist / "favicon.svg").write_text("<svg/>")
    app = make_app(tmp_path, dist=dist)
    with TestClient(app, base_url="https://testserver") as c:  # not logged in: the login page needs the title too
        for path in ("/", "/login", "/s/abc"):
            assert "<title>Quantum Fit</title>" in c.get(path).text
        assert c.get("/favicon.svg").text == "<svg/>"
