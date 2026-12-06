import asyncio
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

import fastapi.routing
import pytest
import uvicorn
from conftest import INIT, StubClient, clean_env, result
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.formparsers import MultiPartParser

from qfit.agent import container
from qfit.agent import orchestrator
from qfit.agent.container import ExecResult, Workspace
from qfit.cli import main
from qfit.web import app as web_app
from qfit.web import routes
from qfit.web import sessions
from qfit.web.app import MAX_BODY_BYTES, MAX_FILE_BYTES, MAX_REQUEST_BYTES, create_app
from qfit.web.routes import WorkspaceLiveSession
from qfit.web.guard import Settings, SpendLedger, cookie_owner, load_settings, make_cookie

REPO = Path(__file__).resolve().parents[2]
PASSCODE = "correct horse battery staple"
SECRET = "ab" * 32
ID = "abcdefghijkl"


STREAM_S = 10.0


@pytest.fixture(autouse=True)
def env(monkeypatch, fake_keys):
    clean_env(monkeypatch)
    monkeypatch.chdir(REPO)
    monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.2)  # an idle stream still sends lines, so stream() can time out
    monkeypatch.setattr(sessions, "END_WAIT_S", 0.1)  # Hangs never answers the interrupt that ending a turn sends
    monkeypatch.setattr(container, "ensure_image", lambda: None)
    monkeypatch.setattr(orchestrator, "image_ready", lambda: True)
    monkeypatch.setattr(container, "remove_stale", lambda label: 0)
    monkeypatch.setattr(routes, "memory_available", lambda: 8 * 1024**3)
    monkeypatch.setattr(routes, "MIN_FREE_DISK_BYTES", 0)  # /tmp may be a small tmpfs
    monkeypatch.setattr(Workspace, "start", lambda self: None)
    monkeypatch.setattr(Workspace, "exec", lambda self, *a, **k: ExecResult(b"", b"", 0, False, 0))
    monkeypatch.setattr(Workspace, "remove", lambda self: None)


class Hangs(StubClient):
    async def receive_response(self):
        await asyncio.Event().wait()
        yield


def make_app(tmp_path, turns=((INIT, result()),), client=StubClient, factory=None, passcode=PASSCODE, **kw):
    def client_factory(options):
        return client(options, list(turns))

    async def stub_start(**k):
        return await WorkspaceLiveSession.start(**k, client_factory=client_factory)

    kw = {"runs": tmp_path / "runs", "dist": tmp_path / "nodist", "basemap": tmp_path / "tiles", "max_jobs": 0, **kw}
    return create_app(Settings(passcode, SECRET, **kw), factory or stub_start)


@contextmanager
def client_for(app, login=True):
    with TestClient(app, base_url="https://testserver") as c:
        if login:
            assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        yield c


def ready(app):
    wait(lambda: app.state.preparing and app.state.preparing[0].done())


def start(c, **body):
    ready(c.app)
    r = c.post("/api/sessions", json={"mode": "live", **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def opened(c):
    """A session that has taken its first message, so a refused message leaves it in place."""
    sid = start(c)
    assert send(c, sid, "Hello").status_code == 202
    wait(lambda: not session_of(c.app, sid).busy)
    return sid


def stream(c, sid, headers=None):
    """Yields (id, event) from the session's SSE stream until it ends or the caller stops; fails after STREAM_S."""
    end = time.monotonic() + STREAM_S
    with c.stream("GET", f"/api/sessions/{sid}/events", headers=headers or {}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        data = None
        for line in r.iter_lines():
            assert time.monotonic() < end, "the stream stalled"
            if line.startswith("data: "):
                data = json.loads(line[6:])
            elif line.startswith("id: "):
                yield int(line[4:]), data


def first(c, sid, n, headers=None):
    got = []
    for item in stream(c, sid, headers):
        got.append(item)
        if len(got) == n:
            break
    return got


def wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def session_of(app, sid):
    return app.state.registry.sessions[sid]


def files_under(path):
    return [p for p in Path(path).rglob("*") if p.is_file()] if Path(path).exists() else []


def send(c, sid, text="Here", files=()):
    return c.post(f"/api/sessions/{sid}/messages", data={"text": text},
                  files=[("files", (name, body, "application/octet-stream")) for name, body in files] or None)


def finished(runs, n=6, id=ID):
    """A session the server finished before, as its log stands on disk: started, n - 2 replies, closed."""
    (runs / id).mkdir(parents=True, exist_ok=True)
    events = [{"type": "session.started", "at": 1.0, "agent": "web", "data": {"mode": "live"}}]
    events += [{"type": "agent.text", "at": 1.0 + i, "agent": "orchestrator", "data": {"text": f"t{i}"}}
               for i in range(n - 2)]
    events.append({"type": "session.closed", "at": float(n), "agent": "web", "data": {"reason": "idle"}})
    (runs / id / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return id


def test_api_requires_auth(tmp_path):
    routes = [("POST", "logout"), ("GET", "config"), ("GET", "history"), ("GET", "samples"), ("POST", "sessions"),
              ("GET", f"sessions/{ID}/events"), ("POST", f"sessions/{ID}/messages"), ("POST", f"sessions/{ID}/close"),
              ("GET", f"sessions/{ID}/files")]
    with client_for(make_app(tmp_path), login=False) as c:
        for method, path in routes:
            r = c.request(method, f"/api/{path}")
            assert r.status_code == 401, (method, path)
            assert r.json() == {"detail": "Enter the passcode to continue."}


def test_tiles_spa_and_health_are_public(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><title>shell</title><body>app shell</body></html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "tiles").mkdir()
    (tmp_path / "tiles" / "world.pmtiles").write_bytes(b"x" * 10)
    with client_for(make_app(tmp_path, dist=dist), login=False) as c:
        assert c.get("/healthz").text == "ok"
        assert "shell" in c.get("/").text
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert "shell" in c.get("/some/view").text
        assert c.get("/tiles/world.pmtiles").content == b"x" * 10
        assert c.get("/api/nothing").status_code == 401  # the API answers nothing without the cookie


def test_app_starts_without_dist(tmp_path):
    with client_for(make_app(tmp_path), login=False) as c:
        assert c.get("/healthz").text == "ok"
        r = c.get("/")
        assert r.status_code == 404 and r.json() == {"detail": "The web client is not built."}


def test_login_wrong_then_right(tmp_path):
    with client_for(make_app(tmp_path), login=False) as c:
        t0 = time.monotonic()
        r = c.post("/api/login", json={"passcode": "not the passcode at all"})
        assert r.status_code == 401 and r.json() == {"detail": "That passcode is not right."}
        assert time.monotonic() - t0 >= web_app.WRONG_DELAY_S  # a public page must not take guesses at full speed
        assert c.get("/api/config").status_code == 401
        r = c.post("/api/login", json={"passcode": PASSCODE})
        assert r.status_code == 204
        cookie = r.headers["set-cookie"]
        assert cookie.startswith("qfit_auth=")
        for attr in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
            assert attr in cookie
        assert c.get("/api/config").status_code == 200
        assert c.post("/api/logout").status_code == 204
        assert c.get("/api/config").status_code == 401


def test_cookie_tamper_rejected(tmp_path):
    now = time.time()
    good = make_cookie(SECRET, now, PASSCODE)
    expiry, mac = good.split(".")
    flipped = mac[:-1] + ("0" if mac[-1] != "0" else "1")
    for bad in [f"{expiry}.{flipped}", f"{int(expiry) + 100}.{mac}", make_cookie("cd" * 32, now, PASSCODE), "", "x",
                ".", f"{expiry}", f"-1.{mac}", f"{expiry}.{mac}.x"]:
        assert cookie_owner(SECRET, bad, now, PASSCODE) is None, bad
    assert cookie_owner(SECRET, good, now, PASSCODE) == "demo"
    with client_for(make_app(tmp_path), login=False) as c:
        assert c.get("/api/config", headers={"Cookie": f"qfit_auth={expiry}.{flipped}"}).status_code == 401
        assert c.get("/api/config", headers={"Cookie": f"qfit_auth={good}"}).status_code == 200


def test_cookie_expired_rejected(tmp_path):
    now = time.time()
    old = make_cookie(SECRET, now - 43201, PASSCODE)
    assert cookie_owner(SECRET, old, now, PASSCODE) is None
    assert cookie_owner(SECRET, make_cookie(SECRET, now - 43000, PASSCODE), now, PASSCODE) == "demo"
    with client_for(make_app(tmp_path), login=False) as c:
        assert c.get("/api/config", headers={"Cookie": f"qfit_auth={old}"}).status_code == 401


def env_file(tmp_path, monkeypatch, **values):
    for k in list(os.environ):
        if k.startswith("QFIT_"):
            monkeypatch.delenv(k)
    path = tmp_path / "env"
    path.write_text("ANTHROPIC_API_KEY=unused\n" + "".join(f"{k}={v}\n" for k, v in values.items()))
    return path


def test_settings_refuse_short_passcode(tmp_path, monkeypatch):
    path = env_file(tmp_path, monkeypatch, QFIT_PASSCODE="short-pass", QFIT_SECRET=SECRET)
    with pytest.raises(RuntimeError) as e:
        load_settings(path)
    assert "QFIT_PASSCODE" in str(e.value) and str(path) in str(e.value)
    assert "short-pass" not in str(e.value)
    path = env_file(tmp_path, monkeypatch, QFIT_PASSCODE=PASSCODE, QFIT_SECRET="ab" * 31)
    with pytest.raises(RuntimeError, match="QFIT_SECRET") as e:
        load_settings(path)
    assert "ab" * 31 not in str(e.value)


def test_settings_read_the_file_then_the_environment(tmp_path, monkeypatch):
    path = env_file(tmp_path, monkeypatch, QFIT_PASSCODE="'from the file, long enough'",
                    QFIT_SECRET=SECRET)
    s = load_settings(path)
    assert (s.live, s.passcode) == (True, "from the file, long enough")
    monkeypatch.setenv("QFIT_PASSCODE", PASSCODE)  # the environment wins over the file
    monkeypatch.setenv("QFIT_LIVE", "off")
    s = load_settings(path)
    assert (s.passcode, s.live) == (PASSCODE, False)


def test_sse_streams_and_resumes_from_last_event_id(tmp_path):
    sid = finished(tmp_path / "runs")
    with client_for(make_app(tmp_path)) as c:
        got = first(c, sid, 5)
        assert [i for i, _ in got] == [0, 1, 2, 3, 4] and got[0][1]["type"] == "session.started"
        again = first(c, sid, 1, {"Last-Event-ID": "3"})
        assert again[0][0] == 4 and again[0][1] == got[4][1]


def test_sse_bad_last_event_id_starts_at_zero(tmp_path):
    sid = finished(tmp_path / "runs")
    with client_for(make_app(tmp_path)) as c:
        for bad in ("abc", "-2", "", "1.5", "1" * 10):
            assert first(c, sid, 1, {"Last-Event-ID": bad})[0][0] == 0


def test_sse_ends_after_session_closed(tmp_path):
    with client_for(make_app(tmp_path, turns=[[INIT, result()]])) as c:
        sid = start(c)
        assert send(c, sid, "One").status_code == 202
        s = session_of(c.app, sid)
        wait(lambda: not s.busy)
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        events = [e for _, e in stream(c, sid)]
        assert events[-1]["type"] == "session.closed" and events[-2]["type"] == "session.finished"
        assert s.log.followers == 0


def test_unknown_or_malformed_session_404(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        for sid in (ID, "..%2F..%2Fx"):
            assert c.get(f"/api/sessions/{sid}/events").status_code == 404
            assert c.post(f"/api/sessions/{sid}/messages", data={"text": "hi"}).status_code == 404


def test_message_to_a_finished_session_is_410(tmp_path):
    sid = finished(tmp_path / "runs")
    with client_for(make_app(tmp_path)) as c:
        r = send(c, sid, "hello")
        assert r.status_code == 410
        assert r.json() == {"detail": f"This session has ended. {sessions.CONTINUE_HINT}"}


def test_upload_accepts_accented_name(tmp_path):
    name = "Données été 2026.xlsx"
    app = make_app(tmp_path, turns=[[INIT, result()]])
    with client_for(app) as c:
        sid = start(c)
        assert send(c, sid, "Our depots", [(name, b"accented")]).status_code == 202
        s = session_of(app, sid)
        wait(lambda: not s.busy)
        assert (s.inputs / name).read_bytes() == b"accented"
        message = next(e for e in s.log.events if e["type"] == "user.message")
        assert message["data"]["files"] == [name]


def test_upload_rejects_folder_in_name(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        for name in ("../x.csv", "a/b.csv"):
            r = send(c, sid, files=[(name, b"a,b\n")])
            assert r.status_code == 400 and r.json() == {"detail": "File names cannot contain folders."}, name
        r = send(c, sid, files=[(".hidden.csv", b"a,b\n")])
        assert r.status_code == 400 and r.json() == {"detail": "File names cannot start with a dot."}
        for name in ("a\x7fb.csv", "a\x1bb.csv"):
            r = send(c, sid, files=[(name, b"a,b\n")])
            assert r.status_code == 400 and r.json() == {"detail": "File names cannot contain control characters."}
        r = send(c, sid, files=[("x" * 117 + ".csv", b"a,b\n")])
        assert r.status_code == 400 and r.json() == {"detail": "File names must be at most 120 characters."}
        assert files_under(session_of(c.app, sid).dir / "upload") == []
        assert send(c, sid, files=[("x" * 116 + ".csv", b"a,b\n")]).status_code == 202


def test_file_name_with_a_newline_is_refused():
    # the test client escapes these in the multipart header, as browsers do; a hand-made request may not
    for name in ("a\nb.csv", "a\tb.csv", "a\0b.csv"):
        with pytest.raises(HTTPException) as e:
            web_app._check_name(name)
        assert e.value.detail == "File names cannot contain control characters."


def test_upload_rejects_extension(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        r = send(c, sid, files=[("run.exe", b"MZ")])
        assert r.status_code == 415 and r.json() == {"detail": "Only CSV, TSV, TXT, XLSX, PDF, DOCX and JSON files "
                                                               "can be attached."}
        assert send(c, sid, files=[("LANES.CSV", b"a,b\n")]).status_code == 202  # case does not matter


def test_upload_rejects_large_file(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        r = send(c, sid, files=[("big.csv", b"x" * (MAX_FILE_BYTES + 1))])
        assert r.status_code == 413 and r.json() == {"detail": "Each file can be at most 25 MB."}
        s = session_of(c.app, sid)
        assert files_under(s.dir / "upload") == [] and not (s.inputs / "big.csv").exists()
        assert not s.busy


def test_upload_rejects_too_many_files(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        r = send(c, sid, files=[(f"f{i}.csv", b"a\n") for i in range(6)])
        assert r.status_code == 400 and r.json() == {"detail": "Attach at most 5 files to one message."}
        assert files_under(session_of(c.app, sid).dir / "upload") == []


def test_upload_rejects_duplicate_names(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        r = send(c, sid, files=[("lanes.csv", b"a\n"), ("lanes.csv", b"b\n")])
        assert r.status_code == 400 and r.json() == {"detail": "Two attached files have the same name."}
        s = session_of(c.app, sid)
        assert files_under(s.dir / "upload") == [] and not (s.inputs / "lanes.csv").exists()


def test_upload_rejects_oversized_request_before_parsing(tmp_path, monkeypatch):
    async def never(self):
        raise AssertionError("the body was parsed")

    monkeypatch.setattr(MultiPartParser, "parse", never)
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        r = c.post(f"/api/sessions/{sid}/messages", content=b"tiny",
                   headers={"Content-Length": str(MAX_REQUEST_BYTES + 1),
                            "Content-Type": "multipart/form-data; boundary=x"})
        assert r.status_code == 413 and r.json() == {"detail": "This message and its files are too large to send."}
    assert MAX_REQUEST_BYTES == 5 * 25 * 2**20 + 2**20


def test_message_needs_text_or_files(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        assert send(c, sid, "  ").status_code == 400
        r = send(c, sid, "x" * 8001)
        assert r.status_code == 400 and r.json() == {"detail": "A message can be at most 8,000 characters."}


def test_message_while_busy_409(tmp_path):
    with client_for(make_app(tmp_path, turns=[[INIT]], client=Hangs)) as c:
        sid = start(c)
        assert send(c, sid, "One").status_code == 202
        r = send(c, sid, "Two", [("lanes.csv", b"a\n")])
        assert r.status_code == 409 and r.json() == {"detail": "The agent is still working on your last message."}
        assert files_under(session_of(c.app, sid).dir / "upload") == []


def test_upload_over_session_quota_is_413(tmp_path, monkeypatch):
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", session_of(c.app, sid).disk_bytes() + 100)
        r = send(c, sid, files=[("lanes.csv", b"a\n")])
        assert r.status_code == 413 and r.json() == {"detail": "This session has no room left for these files."}


def test_live_start_failure_is_503_without_details(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")  # AgentSession.start refuses it
    with client_for(make_app(tmp_path)) as c:
        ready(c.app)
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 503 and r.json() == {"detail": sessions.UNAVAILABLE}
        assert "ANTHROPIC" not in r.text
    assert "ANTHROPIC_BASE_URL" in capsys.readouterr().err  # the server log keeps the reason


def test_web_entry_restricts_environment(monkeypatch):
    dropped = {"HTTPS_PROXY": "http://proxy", "NODE_EXTRA_CA_CERTS": "/ca.pem", "SSL_CERT_FILE": "/ca.pem",
               "AWS_ACCESS_KEY_ID": "AKIA0", "anthropic_api_key": "sk-x", "QFIT_PASSCODE": PASSCODE,
               "QFIT_SECRET": SECRET}
    monkeypatch.setattr(os, "environ", dict(os.environ, **dropped))
    served = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: served.append((app, kw)))
    main(["web", "serve"])
    assert not set(dropped) & set(os.environ)
    app, kw = served[0]
    assert app.state.settings.passcode == PASSCODE and kw["host"] == "127.0.0.1" and kw["port"] == 8470


def test_live_disabled_by_setting(tmp_path):
    with client_for(make_app(tmp_path, live=False)) as c:
        r = c.post("/api/sessions", json={"mode": "live"})
        assert r.status_code == 403 and r.json() == {"detail": "Live sessions are turned off on this server."}
        assert c.get("/api/config").json()["live_enabled"] is False


def test_security_headers(tmp_path):
    with client_for(make_app(tmp_path)) as c:
        for r in (c.get("/healthz"), c.get("/api/config"), c.get("/nothing")):
            assert r.headers["content-security-policy"] == web_app.CSP
            assert r.headers["referrer-policy"] == "no-referrer"
            assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in web_app.CSP and "connect-src 'self'" in web_app.CSP


def test_tiles_range_request(tmp_path):
    (tmp_path / "tiles").mkdir()
    (tmp_path / "tiles" / "world.pmtiles").write_bytes(bytes(range(256)) * 4)
    with client_for(make_app(tmp_path), login=False) as c:
        r = c.get("/tiles/world.pmtiles", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.content == bytes(range(100))


def test_tiles_reject_odd_names(tmp_path):
    (tmp_path / "tiles").mkdir()
    (tmp_path / "secret.pmtiles").write_bytes(b"x")
    (tmp_path / "tiles" / "World.pmtiles").write_bytes(b"x")
    (tmp_path / "tiles" / "world.mbtiles").write_bytes(b"x")
    with client_for(make_app(tmp_path), login=False) as c:
        for name in ("..%2Fsecret.pmtiles", "World.pmtiles", "world.mbtiles", "world.pmtiles.bak",
                     ".pmtiles", "missing.pmtiles"):
            assert c.get(f"/tiles/{name}").status_code == 404, name


def test_serve_refuses_non_loopback(monkeypatch, capsys):
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("bound"))
    with pytest.raises(SystemExit) as e:
        main(["web", "serve", "--host", "0.0.0.0"])
    assert e.value.code not in (0, None) and "127.0.0.1" in str(e.value.code)


def test_unauthenticated_body_is_refused_before_it_is_read(tmp_path):
    with client_for(make_app(tmp_path), login=False) as c:
        r = c.post("/api/sessions", content=b"{not json", headers={"Content-Type": "application/json"})
        assert r.status_code == 401 and r.json() == {"detail": "Enter the passcode to continue."}
        r = c.post("/api/sessions", content=b"x" * (MAX_BODY_BYTES + 1), headers={"Content-Type": "application/json"})
        assert r.status_code == 401


def test_request_bodies_are_capped(tmp_path):
    big = json.dumps({"mode": "live", "continue_from": "x" * MAX_BODY_BYTES}).encode()
    with client_for(make_app(tmp_path), login=False) as c:
        r = c.post("/api/login", content=json.dumps({"passcode": "p" * MAX_BODY_BYTES}).encode(),
                   headers={"Content-Type": "application/json"})
        assert r.status_code == 413 and r.json() == {"detail": "This request is too large."}
        r = c.post("/api/login", content=b"x" * (MAX_BODY_BYTES + 1), headers={"Content-Length": "10"})
        assert r.status_code == 413  # counted as it arrives, whatever the header said
        r = c.post("/api/login", content=iter([b'{"passcode": "', PASSCODE.encode(), b'"}']))  # chunked
        assert r.status_code == 411 and r.json() == {"detail": "This request needs a Content-Length."}
        assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        assert c.post("/api/sessions", content=big, headers={"Content-Type": "application/json"}).status_code == 413
        assert c.post("/api/logout").status_code == 204  # an empty body is fine


def test_cross_site_writes_are_refused(tmp_path):
    with client_for(make_app(tmp_path), login=False) as c:
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "http://testserver"}, {"Origin": "null"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
            r = c.post("/api/login", json={"passcode": PASSCODE}, headers=headers)
            assert r.status_code == 403 and r.json() == {"detail": "This request came from another site."}, headers
        ok = {"Origin": "https://testserver", "Sec-Fetch-Site": "same-origin"}
        assert c.post("/api/login", json={"passcode": PASSCODE}, headers=ok).status_code == 204
        assert c.post("/api/login", json={"passcode": PASSCODE},
                      headers={"Origin": "https://testserver:443", "Host": "testserver:443"}).status_code == 403
        assert c.post("/api/login", json={"passcode": PASSCODE},
                      headers={"Origin": "https://testserver", "Host": "testserver:443"}).status_code == 204
        assert c.get("/api/config", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


def test_unencodable_passcode_is_just_wrong(tmp_path):
    with client_for(make_app(tmp_path), login=False) as c:
        r = c.post("/api/login", content=b'{"passcode": "\\ud800 and more text"}',
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 401 and r.json() == {"detail": "That passcode is not right."}


def test_changing_the_passcode_signs_everyone_out(tmp_path):
    cookie = make_cookie(SECRET, time.time(), PASSCODE)
    with client_for(make_app(tmp_path, passcode="a different passcode entirely"), login=False) as c:
        assert c.get("/api/config", headers={"Cookie": f"qfit_auth={cookie}"}).status_code == 401
    with client_for(make_app(tmp_path), login=False) as c:
        assert c.get("/api/config", headers={"Cookie": f"qfit_auth={cookie}"}).status_code == 200


def test_ended_live_session_stays_open_until_a_new_start_closes_it(tmp_path):
    app = make_app(tmp_path, turns=[[INIT, result("error_max_turns", is_error=True, cost=0.2)]])
    with client_for(app) as c:
        sid = start(c)
        assert send(c, sid, "One").status_code == 202
        s = session_of(app, sid)
        wait(lambda: s.ended and not s.busy)
        assert not s.log.closed
        new = start(c)
        assert s.log.closed and s.log.events[-1]["data"] == {"reason": "session ended"}
        assert new != sid


def test_a_turn_cut_off_by_a_crash_is_booked_at_the_next_start(tmp_path):
    def log(id, *types):
        path = tmp_path / "runs" / id / "events.jsonl"
        path.parent.mkdir(parents=True)
        started = {"type": "session.started", "at": 1, "agent": "web", "data": {"mode": "live", "budget_usd": 1.5}}
        path.write_text("".join(json.dumps(e) + "\n" for e in
                                [started, *({"type": t, "at": 2, "agent": "web", "data": {}} for t in types)]))
        return path

    crashed = log("crashed00001", "user.message", "session.cost")
    log("finished0001", "user.message", "session.finished")
    log("unused000001")
    ledger = SpendLedger(tmp_path / "runs" / "spend.jsonl")
    ledger.add("crashed00001", 0.25)
    with client_for(make_app(tmp_path, live=False)):
        pass
    assert ledger.spent() == 0.25  # a server without live sessions writes nothing
    for _ in range(2):  # booked once
        with client_for(make_app(tmp_path)):
            pass
        assert ledger.spent() == 1.5
    assert json.loads(crashed.read_text().splitlines()[-1])["data"] == {"reason": "server restarted"}


def test_unexpected_error_is_a_plain_sentence(tmp_path, capsys):
    async def broken(*a, **kw):
        raise RuntimeError("boom in /home/someone")

    with client_for(make_app(tmp_path, factory=broken)) as c:
        r = c.post("/api/sessions", json={"mode": "live"})
    assert r.status_code == 500 and r.json() == {"detail": "Something went wrong on the server."}
    assert r.headers["content-security-policy"] == web_app.CSP and "boom" not in r.text
    assert "boom in /home/someone" in capsys.readouterr().err


def test_settings_warn_on_open_file_and_refuse_odd_caps(tmp_path, monkeypatch, capsys):
    path = env_file(tmp_path, monkeypatch, QFIT_PASSCODE=PASSCODE, QFIT_SECRET=SECRET)
    path.chmod(0o600)
    load_settings(path)
    assert capsys.readouterr().err == ""
    path.chmod(0o644)
    load_settings(path)
    assert "chmod 600" in capsys.readouterr().err
    for cap in ("inf", "nan", "0", "-5", "fifty"):
        monkeypatch.setenv("QFIT_USD", cap)
        with pytest.raises(RuntimeError, match="QFIT_USD"):
            load_settings(path)


def test_body_cannot_outgrow_its_declared_length(tmp_path, monkeypatch):
    files = {"files": ("lanes.csv", b"a,b\n" * 2000, "text/csv")}
    with client_for(make_app(tmp_path)) as c:
        sid = opened(c)
        # room for what the header declares, not for what is sent
        monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", session_of(c.app, sid).disk_bytes() + 1000)
        request = c.build_request("POST", "/", files=files)
        body, content_type = request.read(), request.headers["content-type"]
        r = c.post(f"/api/sessions/{sid}/messages", content=body,
                   headers={"Content-Type": content_type, "Content-Length": "100"})
        assert r.status_code == 413 and r.json() == {"detail": "This request is too large."}
        assert files_under(session_of(c.app, sid).dir / "upload") == []


def test_error_after_the_response_started_closes_quietly(tmp_path, monkeypatch, capsys):
    async def breaks(self, start):
        yield 0, {"type": "agent.text", "at": 1.0, "agent": "orchestrator", "data": {"text": "first"}}
        await asyncio.sleep(0.2)  # the first event reaches the client before the failure
        raise RuntimeError("boom in /home/someone")

    monkeypatch.setattr(sessions.EventLog, "follow", breaks)
    sid = finished(tmp_path / "runs")
    with client_for(make_app(tmp_path)) as c:
        with c.stream("GET", f"/api/sessions/{sid}/events") as r:
            assert r.status_code == 200 and r.headers["content-security-policy"] == web_app.CSP
            text = "".join(r.iter_text())
    assert '"first"' in text and "boom" not in text and "Something went wrong" not in text
    assert "boom in /home/someone" in capsys.readouterr().err
