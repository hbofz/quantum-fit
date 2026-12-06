"""The web app: passcode and own-key login, live sessions streamed over SSE, uploads, basemap tiles and the built
client."""
import asyncio
import contextlib
import hmac
import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path, PurePath
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import get_route_path

from qfit.agent import container
from qfit.agent.config import PROFILE
from qfit.agent.quantum_runs import JobCap, QuantumConfig
from qfit.quantum.emulator import CountsCache, make_client
from qfit.web import routes, sessions
from qfit.web.routes import MAX_LIVE, UPLOAD_TYPES, WorkspaceLiveSession, session_router
from qfit.web.guard import (COOKIE, COOKIE_S, DEMO, OWN_KEY_COOKIE_S, RENDER, Settings, SpendLedger, cookie_owner,
                            encoded, make_cookie, request_owner)
from qfit.web.keycheck import KeyRefused, key_owner
from qfit.web.render import Renderer
from qfit.web.sessions import NO_SESSION, Busy, Conflict, Ended, LiveSession, Registry, Unavailable, new_id

MB = 1 << 20
MAX_FILE_BYTES = 25 * MB
MAX_FILES = 5
TOO_MANY_FILES = f"Attach at most {MAX_FILES} files to one message."
MAX_REQUEST_BYTES = MAX_FILES * MAX_FILE_BYTES + MB
MAX_TEXT = 8000
MAX_NAME = 120
TILE_NAME = re.compile(r"[a-z0-9_-]+\.pmtiles")
SWEEP_S = 60
CSP = ("default-src 'self'; img-src 'self' data: blob:; worker-src 'self' blob:; child-src blob:; frame-src 'self'; "
       "style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
SECURITY_HEADERS = [(b"content-security-policy", CSP.encode()), (b"referrer-policy", b"no-referrer"),
                    (b"x-content-type-options", b"nosniff")]
MAX_BODY_BYTES = 64 * 1024  # every request body but a message's
MESSAGES = re.compile(r"/api/sessions/[^/]+/messages")
PREPARING = "The workspace is still being prepared on this server. Try again in a few minutes."
LOW_MEMORY = "This server is short of memory right now, so a new session cannot start. Try again in a few minutes."
LOW_DISK = "This server is short of disk space, so a new session cannot start. Try again later."
SIGN_IN_AGAIN = "Sign in again with your Anthropic key."
OTHER_ACCOUNT = ("This key belongs to a different Anthropic account than the one you signed in with. Sign out and sign "
                 "in again.")
SESSIONS_FULL = ("Both sessions on this site are working on a request right now. Return to one of them, or try again "
                 "once one has answered.")
OTHERS_FULL = "Both sessions on this site are busy with other people's requests right now. Try again in a few minutes."
WRONG_DELAY_S = 1.0
WRONG_CODE = "That access code is not right."
SITE_TITLE = "Quantum Fit"  # the site's name, as web/src/copy.ts gives it
MADE_ROOM = "made room"  # the close reason of an idle session closed so a new one could start


def _refusal(scope, settings: Settings) -> tuple[int, str] | None:
    """What to refuse before the app reads a byte of the body: no login, another site, or a body too large."""
    request, path = Request(scope), scope["path"]
    api, messages, method = re.match(r"/api(/|$)", path), MESSAGES.fullmatch(path), scope["method"]
    if api and path not in ("/api/login", "/api/login/key") and cookie_owner(
            settings.secret, request.cookies.get(COOKIE), time.time(), settings.passcode, settings.key_code) is None:
        return 401, "Enter the passcode to continue."
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    if api:
        site, origin, host = (request.headers.get(h) for h in ("sec-fetch-site", "origin", "host"))
        default_port = {"https": ":443", "http": ":80"}.get(scope["scheme"], "")
        expected = f"{scope['scheme']}://{(host or '').removesuffix(default_port)}"
        if site is not None and site != "same-origin" or origin is not None and origin != expected:
            return 403, "This request came from another site."
    if messages:  # the message route sets its own limits and sentences
        return None
    length = request.headers.get("content-length")
    if length is None or not length.isascii() or not length.isdigit():
        return 411, "This request needs a Content-Length."
    if int(length) > MAX_BODY_BYTES:
        return 413, "This request is too large."
    return None


class Guard:
    """Runs before the app on every request: refuses what _refusal refuses, stops a body that grows past its limit,
    adds the security headers to every response (streamed ones included; the app's policy only where the response
    carries none of its own), and turns an unexpected error into a plain sentence."""

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = message.get("headers", [])
                own = any(k.lower() == b"content-security-policy" for k, _ in headers)
                message["headers"] = [*headers, *(h for h in SECURITY_HEADERS
                                                  if not (own and h[0] == b"content-security-policy"))]
            await send(message)

        async def refuse(status: int, detail: str):
            await JSONResponse({"detail": detail}, status)(scope, receive, send_with_headers)

        if refusal := _refusal(scope, self.settings):
            return await refuse(*refusal)
        limit, received = MAX_REQUEST_BYTES if MESSAGES.fullmatch(scope["path"]) else MAX_BODY_BYTES, 0
        length = Request(scope).headers.get("content-length", "")
        if length.isascii() and length.isdigit():  # a body never gets past what its header declared
            limit = min(limit, int(length))

        async def counted():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "This request is too large.")
            return message

        try:
            await self.app(scope, counted, send_with_headers)
        except Exception:
            traceback.print_exc()  # the details stay in the server log
            if not started:
                await refuse(500, "Something went wrong on the server.")


class ClientFiles(StaticFiles):
    """The built client: its files, index.html for any other path, and a sentence when it is not built. With a title,
    index.html carries it, and attrs go on its <html> element, so even the login page knows whether the own-key door
    is on before it asks the server."""

    def __init__(self, *args, title: str | None = None, attrs: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.title, self.attrs = title, attrs

    async def check_config(self) -> None:  # a missing build is answered per request instead
        pass

    async def get_response(self, path: str, scope) -> Response:
        if re.match(r"/api(/|$)", get_route_path(scope)):  # before normalising, which can drop the prefix
            return JSONResponse({"detail": "Not Found"}, 404)
        if not Path(self.directory).is_dir():
            return JSONResponse({"detail": "The web client is not built."}, 404)
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as e:
            if e.status_code != 404:
                raise
            response = await super().get_response("index.html", scope)
        if self.title and isinstance(response, FileResponse) and Path(response.path).name == "index.html":
            html = Path(response.path).read_text(encoding="utf-8")
            html = re.sub(r"<title>.*?</title>", f"<title>{self.title}</title>", html, count=1)
            return HTMLResponse(re.sub(r"<html\b", f"<html {self.attrs}", html, count=1) if self.attrs else html)
        return response


class Login(BaseModel):
    passcode: str


class KeyLogin(BaseModel):
    access_code: str
    api_key: str


class Declared(BaseModel):
    """A file the first message will carry, declared when the session starts so a refusal comes before it exists."""
    name: str
    bytes: int = Field(ge=0)


class NewSession(BaseModel):
    mode: Literal["live"] = "live"
    continue_from: str | None = None
    files: list[Declared] = Field(default_factory=list)  # new_session refuses more than MAX_FILES in words


def _check_name(name) -> None:
    if not isinstance(name, str) or not name or name != PurePath(name).name:
        raise HTTPException(400, "File names cannot contain folders.")
    if re.search(r"[\x00-\x1f\x7f]", name):
        raise HTTPException(400, "File names cannot contain control characters.")
    if len(name) > MAX_NAME:
        raise HTTPException(400, f"File names must be at most {MAX_NAME} characters.")
    if name.startswith("."):
        raise HTTPException(400, "File names cannot start with a dot.")
    if not name.lower().endswith(UPLOAD_TYPES):
        raise HTTPException(415, "Only CSV, TSV, TXT, XLSX, PDF, DOCX and JSON files can be attached.")


def _save(files: list[UploadFile], dest: Path) -> list[Path]:
    """Copy each upload into dest, counting bytes; raises 413 at the first file over the limit."""
    saved = []
    for f in files:
        path, size = dest / f.filename, 0
        with open(path, "xb") as out:
            while chunk := f.file.read(MB):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise HTTPException(413, "Each file can be at most 25 MB.")
                out.write(chunk)
        saved.append(path)
    return saved


async def _deliver(s: LiveSession, form) -> None:
    """Checks the message and its files, saves the files and sends it; a refused message keeps no file."""
    text = form.get("text", "")
    files = form.getlist("files")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise HTTPException(400, f"A message can be at most {MAX_TEXT:,} characters.")
    if not all(isinstance(f, UploadFile) for f in files):
        raise HTTPException(400, "This message could not be read.")
    for f in files:
        _check_name(f.filename)
    names = [f.filename for f in files]
    if len(set(names)) < len(names):
        raise HTTPException(400, "Two attached files have the same name.")
    if not text.strip() and not files:
        raise HTTPException(400, "Write a message or attach a file.")
    dest = None
    try:
        if files:  # one folder per message, so a turn still reading its uploads is never overwritten
            (s.dir / "upload").mkdir(exist_ok=True)
            dest = Path(tempfile.mkdtemp(dir=s.dir / "upload"))
            saved = await asyncio.to_thread(_save, files, dest)
        else:
            saved = []
        await s.send(text, saved)
    except BaseException as e:
        if dest is not None:
            shutil.rmtree(dest, ignore_errors=True)
        if isinstance(e, (Busy, Conflict)):
            raise HTTPException(409, str(e)) from None
        if isinstance(e, Ended):
            raise HTTPException(410, str(e)) from None
        raise


def create_app(settings: Settings, session_factory=WorkspaceLiveSession.start) -> FastAPI:
    registry = Registry(settings.runs)
    ledger = SpendLedger(settings.runs / "spend.jsonl", settings.cap_usd)
    own_key_ledger = SpendLedger(settings.runs / "spend-own-key.jsonl")  # its cap is never checked

    def ledger_for(owner: str) -> SpendLedger:
        return ledger if owner == DEMO else own_key_ledger
    live_lock = asyncio.Lock()  # one live start at a time, so two requests cannot both take the last slot
    repo = Path.cwd()
    label = container.instance_label(settings.runs)
    jobs_log = settings.runs / "emulator_jobs.jsonl"
    quantum = QuantumConfig(cache=CountsCache(settings.runs / "quantum_cache.jsonl"), jobs_log=jobs_log,
                            cap=JobCap(jobs_log, settings.max_jobs),
                            make_client=make_client if settings.max_jobs else None,
                            emu_python=settings.emu_python or None)
    preparing: list[asyncio.Task] = []  # the workspace image build, once the site has started it
    renderer = (Renderer(settings.self_url,
                         lambda: make_cookie(settings.secret, time.time(), settings.passcode, RENDER))
                if settings.self_url else None)

    def prepare_image() -> None:
        try:
            container.ensure_image()
        except Exception:  # sessions then refuse to start, since the image is not ready
            traceback.print_exc()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async def sweep():
            while True:
                await asyncio.sleep(SWEEP_S)
                try:
                    await registry.sweep(time.monotonic())
                except Exception:
                    traceback.print_exc()

        # A site removes only its own containers and settles only its own sessions, and only when it runs live
        # sessions, so a test server never touches the running site's.
        if settings.live:
            try:
                await asyncio.to_thread(container.remove_stale, label)
            except Exception:
                traceback.print_exc()
            preparing.append(asyncio.create_task(asyncio.to_thread(prepare_image)))
            try:
                registry.settle(ledger_for)
            except Exception:
                traceback.print_exc()
        sweeper = asyncio.create_task(sweep())
        try:
            yield
        finally:
            sweeper.cancel()
            await registry.close_all()
            if renderer is not None:
                await renderer.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.registry = registry
    app.state.preparing = preparing
    app.add_middleware(Guard, settings=settings)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "This request is missing a value or has one out of range."}, 422)

    def session_for(id: str, owner: str = Depends(request_owner)):
        s = registry.get(id, owner)
        if s is None:
            raise HTTPException(404, NO_SESSION)
        return s

    def reserved() -> float:
        """What the demo's open sessions may still spend; own-key sessions spend on their own key."""
        return sum(max(s.budget_usd - s.cost_usd, 0.0) for s in live_open() if s.owner == DEMO)

    def live_open() -> list[LiveSession]:
        """Every live session until its log closes, ended ones included: a closing session may still book spend."""
        return [s for s in registry.sessions.values() if isinstance(s, LiveSession) and not s.log.closed]

    wrong_lock = asyncio.Lock()  # wrong codes wait their turn, so guessing runs at most one try per WRONG_DELAY_S

    @app.post("/api/login", status_code=204)
    async def login(body: Login, response: Response):
        if not hmac.compare_digest(encoded(body.passcode), encoded(settings.passcode)):
            async with wrong_lock:
                await asyncio.sleep(WRONG_DELAY_S)
            raise HTTPException(401, "That passcode is not right.")
        response.set_cookie(COOKIE, make_cookie(settings.secret, time.time(), settings.passcode), max_age=COOKIE_S, path="/",
                            secure=True, httponly=True, samesite="strict")

    @app.post("/api/login/key", status_code=204)
    async def login_key(body: KeyLogin, response: Response):
        if not settings.key_code:
            raise HTTPException(404, "Not Found")
        if not hmac.compare_digest(encoded(body.access_code), encoded(settings.key_code)):
            async with wrong_lock:
                await asyncio.sleep(WRONG_DELAY_S)
            raise HTTPException(401, WRONG_CODE)
        try:
            owner = await asyncio.to_thread(key_owner, body.api_key.strip())
        except KeyRefused as e:
            if e.status == 401:  # so a good access code cannot be used to try keys at full speed
                async with wrong_lock:
                    await asyncio.sleep(WRONG_DELAY_S)
            raise HTTPException(e.status, str(e)) from None
        cookie = make_cookie(settings.secret, time.time(), settings.passcode, owner, settings.key_code)
        response.set_cookie(COOKIE, cookie, max_age=OWN_KEY_COOKIE_S, path="/", secure=True, httponly=True,
                            samesite="strict")

    api = APIRouter(prefix="/api")  # Guard has already checked the login cookie

    @api.post("/logout", status_code=204)
    async def logout(response: Response):
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")

    @api.get("/config")
    async def config(owner: str = Depends(request_owner)):
        return {"live_enabled": settings.live, "who": "demo" if owner in (DEMO, RENDER) else "own-key",
                "own_key": bool(settings.key_code)}

    def render_for(session_id: str):
        return lambda artifact: renderer.render(session_id, artifact)

    async def start_session(continue_from: str | None, owner: str, api_key: str | None) -> WorkspaceLiveSession:
        if owner == DEMO and not ledger.can_start(PROFILE.max_budget_usd, reserved()):
            raise HTTPException(403, "The site's spending limit is reached. Ask for the limit to be raised to start "
                                     "a new session.")
        try:
            return await session_factory(id=new_id(), root=settings.runs, on_cost=ledger_for(owner).add, repo=repo,
                                         quantum=quantum, workspace_label=label,
                                         render_for=render_for if renderer else None,
                                         seed_from=settings.runs / continue_from if continue_from else None,
                                         owner=owner, api_key=api_key)
        except Unavailable as e:
            raise HTTPException(503, str(e)) from None

    def check_start(continue_from: str | None, owner: str) -> None:
        if not settings.live:
            raise HTTPException(403, "Live sessions are turned off on this server.")
        if not preparing or not preparing[0].done():
            raise HTTPException(503, PREPARING)
        if routes.memory_available() < routes.MIN_FREE_BYTES:
            raise HTTPException(503, LOW_MEMORY)
        settings.runs.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(settings.runs).free < routes.MIN_FREE_DISK_BYTES:
            raise HTTPException(503, LOW_DISK)
        if continue_from is not None:
            old = registry.get(continue_from, owner)
            if old is None or isinstance(old, LiveSession) and not old.log.closed:
                raise HTTPException(404, NO_SESSION)

    async def session_key(owner: str, header: str | None) -> str | None:
        """The key an own-key session runs on, checked to belong to the account the person signed in with. The demo
        runs on the site's key, whatever the request carries."""
        if owner == DEMO:
            return None
        key = (header or "").strip()
        if not key:
            raise HTTPException(401, SIGN_IN_AGAIN)
        try:
            found = await asyncio.to_thread(key_owner, key)
        except KeyRefused as e:
            raise HTTPException(e.status, str(e)) from None
        if found != owner:
            raise HTTPException(403, OTHER_ACCOUNT)
        return key

    @api.post("/sessions", status_code=201)
    async def new_session(body: NewSession, owner: str = Depends(request_owner),
                          x_anthropic_key: str | None = Header(None)):
        if len(body.files) > MAX_FILES:
            raise HTTPException(400, TOO_MANY_FILES)
        for f in body.files:
            _check_name(f.name)
        if len({f.name for f in body.files}) < len(body.files):
            raise HTTPException(400, "Two attached files have the same name.")
        if any(f.bytes > MAX_FILE_BYTES for f in body.files):
            raise HTTPException(413, "Each file can be at most 25 MB.")
        check_start(body.continue_from, owner)
        api_key = await session_key(owner, x_anthropic_key)
        async with live_lock:
            for o in live_open():
                if o.ended:  # it has booked what it owes, so closing it now frees its slot and reservation
                    await o.close("session ended")
            held = live_open()
            if len(held) >= MAX_LIVE:
                # A session waiting for its next message holds no work, so the least recently active one is closed
                # to make room; its files and history stay, and it can be continued in a new session.
                waiting = sorted((o for o in held if not o.busy), key=lambda o: o.last_activity)
                for o in waiting[:len(held) - MAX_LIVE + 1]:
                    await o.close(MADE_ROOM)
                held = live_open()
            if len(held) >= MAX_LIVE:
                mine = [o.id for o in held if o.owner == owner]
                if mine:  # never another person's session
                    return JSONResponse({"detail": SESSIONS_FULL, "session": mine[0]}, 429)
                return JSONResponse({"detail": OTHERS_FULL}, 429)
            s = await start_session(body.continue_from, owner, api_key)
        registry.sessions[s.id] = s
        return {"id": s.id}

    @api.get("/sessions/{id}/events", response_class=EventSourceResponse)
    async def events(s=Depends(session_for), last_event_id: str | None = Header(None)):
        start = int(last_event_id) + 1 if last_event_id and re.fullmatch(r"[0-9]{1,9}", last_event_id) else 0
        async with contextlib.aclosing(s.log.follow(start)) as stream:
            async for i, e in stream:  # an ephemeral event has no id, so Last-Event-ID names the last logged one
                yield ServerSentEvent(data=e) if i is None else ServerSentEvent(data=e, id=str(i))

    @api.post("/sessions/{id}/messages", status_code=202)
    async def message(request: Request, s=Depends(session_for)):
        if not isinstance(s, LiveSession):  # a finished session refuses with the reason
            try:
                await s.send("", [])
            except Ended as e:
                raise HTTPException(410, str(e)) from None
        try:
            await receive_message(request, s)
        except StarletteHTTPException as e:
            # A new session whose first message is refused is removed, so no empty session is left behind; no turn ran,
            # so nothing is booked, and the answer says so for the page to start afresh. A session that has already
            # ended (410) stays to be read and continued, and so does a continued one, which holds a copied workspace.
            if (isinstance(s, WorkspaceLiveSession) and e.status_code != 410 and s.continued_from is None
                    and not any(ev["type"] == "user.message" for ev in s.log.events)):
                await s.close("message refused")
                registry.sessions.pop(s.id, None)
                await asyncio.to_thread(shutil.rmtree, s.dir, True)
                return JSONResponse({"detail": e.detail, "discarded": True}, e.status_code, headers=e.headers)
            raise

    async def receive_message(request: Request, s: LiveSession) -> None:
        length = request.headers.get("content-length", "")
        if not length.isascii() or not length.isdigit():
            raise HTTPException(411, "This message could not be sent. Try again.")
        if int(length) > MAX_REQUEST_BYTES:
            raise HTTPException(413, "This message and its files are too large to send.")
        if await asyncio.to_thread(s.disk_bytes) + int(length) > sessions.MAX_SESSION_BYTES:
            raise HTTPException(413, "This session has no room left for these files.")
        try:
            form = await request.form(max_files=MAX_FILES, max_fields=10)
        except StarletteHTTPException as e:
            if e.status_code == 413:  # Guard stopped a body longer than its Content-Length
                raise
            if "Too many files" in str(e.detail):
                raise HTTPException(400, TOO_MANY_FILES) from None
            raise HTTPException(400, "This message could not be read.") from None
        try:
            await _deliver(s, form)
        finally:
            await form.close()

    @api.post("/sessions/{id}/close", status_code=204)
    async def close(s=Depends(session_for)):
        await s.close("closed by viewer")

    app.include_router(api)
    app.include_router(session_router(settings, registry))

    @app.get("/tiles/{name}")
    async def tiles(name: str):
        if not TILE_NAME.fullmatch(name) or not (settings.basemap / name).is_file():
            raise HTTPException(404, "There is no map tile file by that name.")
        return FileResponse(settings.basemap / name, media_type="application/octet-stream")

    @app.get("/healthz")
    async def healthz():
        return Response("ok", media_type="text/plain")

    own_key = "on" if settings.key_code else "off"
    app.mount("/", ClientFiles(directory=settings.dist, html=True, check_dir=False, title=SITE_TITLE,
                                attrs=f'data-own-key="{own_key}"'))
    return app
