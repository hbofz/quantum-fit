import asyncio
import http.server
import io
import json
import socket
import struct
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from PIL import Image

from qfit.agent.outputs import Artifact, ArtifactStore
from qfit.web import render
from qfit.web.app import create_app
from qfit.web.guard import Settings, make_cookie

REPO = Path(__file__).resolve().parents[2]
DIST = REPO / "web" / "dist"
PASSCODE = "correct horse battery staple"
SECRET = "ab" * 32
ID = "abcdefghijkl"


def chromium_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not ((DIST / "index.html").exists() and chromium_installed()),
                                reason="needs the built client and Playwright's Chromium")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cookie() -> str:
    return make_cookie(SECRET, time.time(), PASSCODE)


@contextmanager
def thread_server(server, started):
    t = threading.Thread(target=server.serve_forever if hasattr(server, "serve_forever") else server.run, daemon=True)
    t.start()
    end = time.monotonic() + 10
    while not started():
        assert time.monotonic() < end, "the server did not start"
        time.sleep(0.05)
    try:
        yield
    finally:
        if hasattr(server, "serve_forever"):
            server.shutdown()
            server.server_close()
        else:
            server.should_exit = True
        t.join(10)


@pytest.fixture
def site(tmp_path):
    """The site serving the built client on a loopback port, with one finished session to add outputs to."""
    runs, port = tmp_path / "runs", free_port()
    url = f"http://127.0.0.1:{port}"
    (runs / ID).mkdir(parents=True)
    (runs / ID / "events.jsonl").write_text(json.dumps(
        {"type": "session.started", "at": 1.0, "agent": "web",
         "data": {"mode": "live", "profile": "default", "budget_usd": 6.0}}) + "\n")
    app = create_app(Settings(PASSCODE, SECRET, live=False, max_jobs=0, runs=runs, dist=DIST,
                              basemap=tmp_path / "tiles", self_url=url))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    with thread_server(server, lambda: server.started):
        yield url, ArtifactStore(runs / ID / "artifacts", f"/api/sessions/{ID}/artifacts")


def shoot(url: str, artifact, **kw):
    async def go():
        r = render.Renderer(url, cookie, **kw)
        try:
            return await r.render(ID, artifact)
        finally:
            await r.close()

    return asyncio.run(go())


def png(colour, size=(400, 300)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


BAR = {"$schema": "https://vega.github.io/schema/vega-lite/v5.json", "mark": "bar",
       "data": {"values": [{"depot": "North", "cost": 12}, {"depot": "South", "cost": 30},
                           {"depot": "East", "cost": 21}]},
       "encoding": {"x": {"field": "depot", "type": "nominal"}, "y": {"field": "cost", "type": "quantitative"}}}


def test_render_returns_viewport_png(site):
    url, store = site
    a = store.add("Cost by depot", "chart", "vega-lite", "", json.dumps(BAR).encode(), "json",
                  "/workspace/outputs/c.json", None)
    shot = shoot(url, a)
    assert isinstance(shot, bytes), shot
    assert shot[:8] == b"\x89PNG\r\n\x1a\n" and shot[12:16] == b"IHDR"
    assert struct.unpack(">II", shot[16:24]) == (1280, 800)
    assert len(Image.open(io.BytesIO(shot)).convert("RGB").getcolors(1 << 20)) > 1


def test_render_shows_the_caption(site):
    """The agent sees what the viewer sees, the caption above the output included."""
    url, store = site
    plain = store.add("Cost by depot", "chart", "vega-lite", "", json.dumps(BAR).encode(), "json",
                      "/workspace/outputs/c.json", None)
    captioned = store.add("Cost by depot", "chart", "vega-lite", "South costs most, at 30 a week.",
                          json.dumps(BAR).encode(), "json", "/workspace/outputs/c.json", None)
    without, with_caption = shoot(url, plain), shoot(url, captioned)
    assert isinstance(without, bytes) and isinstance(with_caption, bytes)
    # below the panel head, which differs only in its version, the caption moves everything down
    body = (0, 64, 1280, 800)
    a = Image.open(io.BytesIO(without)).convert("L").crop(body)
    b = Image.open(io.BytesIO(with_caption)).convert("L").crop(body)
    assert a.tobytes() != b.tobytes()


def test_render_unknown_artifact_is_a_sentence(site):
    url, store = site
    a = store.add("Cost by depot", "chart", "vega-lite", "", json.dumps(BAR).encode(), "json",
                  "/workspace/outputs/c.json", None)
    missing = Artifact(**{**a.to_json(), "id": "a99"})
    assert shoot(url, missing) == "There is no output by that id."


NEVER_READY = b"<!doctype html><title>Waiting</title><p>Still drawing</p>"


def never_ready_server(page: bytes, hits: list | None = None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if hits is not None:
                hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):
            pass

    return http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def test_render_timeout_is_a_sentence(tmp_path):
    server = never_ready_server(NEVER_READY)
    a = ArtifactStore(tmp_path, "/x").add("Page", "html", "html", "", b"<p>x</p>", "html", "/workspace/outputs/p.html",
                                          None)
    with thread_server(server, lambda: True):
        began = time.monotonic()
        said = shoot(f"http://127.0.0.1:{server.server_address[1]}", a, timeout_s=2)
        assert said == "The page did not finish drawing within 2 seconds."
        assert time.monotonic() - began < 10


def test_renderer_reaches_no_other_origin(tmp_path):
    hits = []
    other = never_ready_server(b"", hits)
    port = other.server_address[1]
    page = (f'<!doctype html><img src="http://127.0.0.1:{port}/img"><script>fetch("http://127.0.0.1:{port}/fetch")'
            f'.catch(() => 0)</script>').encode()
    server = never_ready_server(page)
    a = ArtifactStore(tmp_path, "/x").add("Page", "html", "html", "", b"<p>x</p>", "html", "/workspace/outputs/p.html",
                                          None)
    with thread_server(other, lambda: True), thread_server(server, lambda: True):
        shoot(f"http://127.0.0.1:{server.server_address[1]}", a, timeout_s=2)
    assert hits == []


def reachable_ip() -> str:
    """This machine's address on its outward network, or loopback when it has none; connecting UDP sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def test_renderer_sends_no_webrtc_traffic(tmp_path):
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(("0.0.0.0", 0))
    listener.settimeout(0.2)
    stun = f"stun:{reachable_ip()}:{listener.getsockname()[1]}"
    probe = (f'try {{ const pc = new RTCPeerConnection({{iceServers: [{{urls: "{stun}"}}]}}); '
             f'pc.createDataChannel("x"); pc.createOffer().then((o) => pc.setLocalDescription(o)); }} catch (e) {{}}')
    page = (f'<!doctype html><script>{probe}</script>'
            f'<iframe sandbox="allow-scripts" srcdoc="<script>{probe.replace(chr(34), "&quot;")}</script>"></iframe>')
    server = never_ready_server(page.encode())
    a = ArtifactStore(tmp_path, "/x").add("Page", "html", "html", "", b"<p>x</p>", "html", "/workspace/outputs/p.html",
                                          None)
    packets = []
    with listener, thread_server(server, lambda: True):
        shoot(f"http://127.0.0.1:{server.server_address[1]}", a, timeout_s=3)
        end = time.monotonic() + 1
        while time.monotonic() < end:
            try:
                packets.append(listener.recvfrom(2048))
            except TimeoutError:
                pass
    assert packets == []


def test_render_without_a_browser_is_a_sentence(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("no browser here")

    monkeypatch.setattr(render, "async_playwright", broken)
    a = ArtifactStore(tmp_path, "/x").add("Page", "html", "html", "", b"<p>x</p>", "html", "/workspace/outputs/p.html",
                                          None)
    assert shoot("http://127.0.0.1:9", a) == "The renderer is not available on this server."


def test_deck_renders_as_contact_sheet(site):
    url, store = site
    colours = [(200, 30, 30), (30, 160, 40), (30, 60, 200), (220, 180, 20), (150, 40, 170), (20, 170, 170)]
    deck = store.add("Board deck", "file", "pptx", "", b"PK", "pptx", "/workspace/outputs/d.pptx", {"pages": 6})
    for n, colour in enumerate(colours, 1):
        store.page_path(deck, n).write_bytes(png(colour))
    shot = shoot(url, deck)
    assert isinstance(shot, bytes), shot
    counts = {c: n for n, c in Image.open(io.BytesIO(shot)).convert("RGB").getcolors(1 << 20)}
    assert all(counts.get(c, 0) > 10_000 for c in colours), {c: counts.get(c, 0) for c in colours}


def test_site_hands_each_session_a_renderer(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from qfit.agent import container
    from qfit.web import routes

    monkeypatch.setattr(container, "ensure_image", lambda: None)
    monkeypatch.setattr(container, "remove_stale", lambda label: 0)
    monkeypatch.setattr(routes, "memory_available", lambda: 8 * 1024**3)
    monkeypatch.setattr(routes, "MIN_FREE_DISK_BYTES", 0)  # /tmp may be a small tmpfs
    closed, given = [], {}
    monkeypatch.setattr(render.Renderer, "close", lambda self: closed.append(self) or asyncio.sleep(0))
    monkeypatch.setattr(render.Renderer, "render", lambda self, sid, a: asyncio.sleep(0, (self.base_url, sid, a)))

    async def factory(**k):
        given.update(k)
        raise routes.Unavailable("stop here")

    app = create_app(Settings(PASSCODE, SECRET, max_jobs=0, runs=tmp_path / "runs",
                              dist=tmp_path / "nodist", self_url="http://127.0.0.1:9"), session_factory=factory)
    with TestClient(app, base_url="https://testserver") as c:
        assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        end = time.monotonic() + 5
        while not (app.state.preparing and app.state.preparing[0].done()):
            assert time.monotonic() < end
            time.sleep(0.02)
        assert c.post("/api/sessions", json={"mode": "live"}).status_code == 503
        render_one = given["render_for"]("s1")
        assert c.portal.call(render_one, "artifact") == ("http://127.0.0.1:9", "s1", "artifact")
    assert len(closed) == 1


def test_renderer_keeps_the_chromium_sandbox(site):
    """Playwright turns the OS sandbox off unless asked. With it on, no process the browser starts carries
    --no-sandbox, and the zygote that forks the renderers sits in a user namespace of its own."""
    import os
    import subprocess

    me = os.readlink("/proc/self/ns/user")

    def children() -> dict[str, tuple[str, bool]]:
        listed = subprocess.run(["ps", "-ewwo", "pid,args"], capture_output=True, text=True).stdout
        found = {}
        for line in listed.splitlines():
            if "--type=" in line:
                pid = line.split()[0]
                try:
                    found[pid] = (line, os.readlink(f"/proc/{pid}/ns/user") != me)
                except OSError:  # gone since the listing
                    pass
        return found

    url, store = site
    a = store.add("Cost by depot", "chart", "vega-lite", "", json.dumps(BAR).encode(), "json",
                  "/workspace/outputs/c.json", None)
    before = children()

    async def go():
        r = render.Renderer(url, cookie)
        try:
            assert isinstance(await r.render(ID, a), bytes)
            return {pid: seen for pid, seen in children().items() if pid not in before}
        finally:
            await r.close()

    mine = asyncio.run(go())
    assert mine and not any("--no-sandbox" in line for line, _ in mine.values())
    assert any("--type=zygote" in line and own for line, own in mine.values())
