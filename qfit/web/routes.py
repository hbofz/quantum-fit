"""The web app's session routes: live sessions with a workspace computer, their history and continuation, samples, and
the routes that serve published artifacts and workspace files without letting agent bytes run on the app's origin."""
import asyncio
import json
import os
import re
import shutil
import stat
import tomllib
import traceback
from collections.abc import Callable
from urllib.parse import quote
from functools import lru_cache
from pathlib import Path

from claude_agent_sdk import ClaudeSDKClient
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse

from qfit.agent.config import PROFILE
from qfit.agent.container import confined_open
from qfit.agent.events import ORCHESTRATOR
from qfit.agent.orchestrator import WorkspaceSession
from qfit.agent.outputs import INPUT_PARTS, INPUT_PREVIEWS, ArtifactStore, Render, make_input_preview
from qfit.agent.quantum_runs import QuantumConfig, record_view
from qfit.agent.errors import ToolError
from qfit.quantum.placement import memory_available  # noqa: F401  (app.py checks it before a session starts)
from qfit.web.guard import DEMO, Settings, request_owner
from qfit.web.sessions import NO_SESSION, NOT_WORKING, EventLog, LiveSession, NotWorking, Registry, Unavailable

SESSION_IDLE_S = 2700
MAX_LIVE = 2
MIN_FREE_BYTES = 4608 * 1024**2  # room for one more workspace container to reach its 4 GB (so a second session
# usually only starts while the first is light; accepted, the site is rarely busy)
MIN_FREE_DISK_BYTES = 5 * 1024**3  # what must stay free on the runs folder's disk for a new session to start
UPLOAD_TYPES = (".csv", ".tsv", ".txt", ".xlsx", ".pdf", ".docx", ".json")
SAMPLES_DIR = Path("samples")
FRAME_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
             "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'; "
             "sandbox allow-scripts")
FILE_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"
SEED_AREAS = ("inputs", "outputs", "work")
MAX_DOWNLOAD_BYTES = 50 * 1_048_576
MAX_RECORD_BYTES = 5 * 1_048_576
HISTORY_MAX = 1000  # rows a single /api/history request returns; the client asks again from an offset past it
JOB_ID = re.compile(r"q[0-9]{1,6}")
PREVIEW_KEY = re.compile(r"[0-9a-f]{12}")
NO_FILE = "There is no file at that path."
PART_TYPES = {"png": "image/png", "json": "application/json", "txt": "text/plain; charset=utf-8"}
NO_RECORD = "There is no quantum run record by that id."
MAX_LISTED = 1000  # A listing stops here; page it if sessions ever hold more files


def _real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _special(folder: str, names: list[str]) -> set[str]:
    """The entries copytree must skip: anything but a regular file, a directory or a symlink, such as a FIFO, which
    the copy would refuse or block on."""
    skipped = set()
    for name in names:
        try:
            mode = os.lstat(os.path.join(folder, name)).st_mode
        except OSError:  # removed since the listing
            skipped.add(name)
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skipped.add(name)
    return skipped


def seed_workspace(old: Path, new: Path) -> None:
    """Copy the inputs, outputs and work areas of an earlier workspace without following any symlink: an area that is
    itself a symlink is skipped, symlinks inside an area are copied as symlinks, and special files are left out."""
    for area in SEED_AREAS:
        if _real_dir(old / area):
            shutil.copytree(old / area, new / area, symlinks=True, dirs_exist_ok=True, ignore=_special)


def continuation_summary(events: list[dict], limit: int = 6000) -> str:
    """Each turn's message and the last thing the agent said in it, then the published outputs and the fit verdict,
    cut from the start of the oldest turn to at most limit characters."""
    turns: list[list[str]] = []
    titles: list[str] = []
    fit = ""
    for e in events:
        type, data = e.get("type"), e.get("data") or {}
        if type == "user.message":
            turns.append([str(data.get("text", "")), ""])
        elif type == "agent.text" and e.get("agent") == ORCHESTRATOR and turns and not data.get("error"):
            turns[-1][1] = str(data.get("text", ""))
        elif type == "output" and data.get("title") not in titles:
            titles.append(data.get("title"))
        elif type == "fit":
            fit = str(data.get("sentence", ""))
    parts = [f"The person wrote: {said}\n\nThe agent answered: {answer or '(no answer)'}" for said, answer in turns]
    if titles:
        parts.append("Published outputs: " + "; ".join(map(str, titles)) + ".")
    if fit:
        parts.append(f"Quantum fit: {fit}")
    return "\n\n".join(parts)[-limit:]


def short_title(text: str, limit: int = 80) -> str:
    """The first words of a message, cut at a word boundary and closed with an ellipsis when it runs on."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit + 1].rsplit(" ", 1)[0] if " " in text[:limit + 1] else text[:limit]
    return cut.rstrip(" ,;:.-(") + "\u2026"


@lru_cache(maxsize=4096)
def _summary(path: Path, mtime_ns: int, size: int) -> dict | None:
    """One session log's history row, or None for a log that does not start a session. Cached by the log's time and
    size, so a log read once is read again only after it changes."""
    events = EventLog.load(path).events
    if not events or events[0].get("type") != "session.started":
        return None
    text = next((e["data"].get("text", "") for e in events if e.get("type") == "user.message"), "")
    verdict, replied, asked, jobs = None, False, False, {}
    for e in events:
        kind, data = e.get("type"), e.get("data") or {}
        if kind == "fit":
            verdict = data.get("verdict")
        elif kind == "user.message":
            asked = True
        elif kind == "agent.text" and e.get("agent") == ORCHESTRATOR and data.get("text") and not data.get("error"):
            replied = True
        elif kind == "quantum.job" and JOB_ID.fullmatch(str(data.get("job_id", ""))):
            jobs[int(data["job_id"][1:])] = data.get("state")
    running = [n for n, state in jobs.items() if state in ("queued", "running")]
    return {"id": path.parent.name, "owner": events[0]["data"].get("owner", DEMO),
            "title": short_title(text) or "Untitled session", "started_at": events[0]["at"],
            "closed": events[-1].get("type") == "session.closed",
            "outputs": len({(e.get("data") or {}).get("title") for e in events if e.get("type") == "output"}),
            "verdict": verdict, "replied": replied, "asked": asked, "run": max(running, default=None)}


def history(root: Path) -> list[dict]:
    """The sessions under root, newest first, with the last fit verdict, whether the agent replied and the
    person asked, and the number of the newest quantum run still queued or running. Each row is a fresh copy."""
    found = []
    for path in Path(root).glob("*/events.jsonl"):
        try:
            st = path.stat()
        except OSError:  # removed since the listing
            continue
        row = _summary(path, st.st_mtime_ns, st.st_size)
        if row is not None:
            found.append(dict(row))
    found.sort(key=lambda h: h["started_at"], reverse=True)
    return found


def load_samples(dir: Path) -> list[dict]:
    """Each dir/<id>/sample.toml with the data files beside it, sorted by id. A sample whose data is not there yet,
    such as one fetched by a script, is left out."""
    samples = []
    for toml in sorted(Path(dir).glob("*/sample.toml")):
        meta = tomllib.loads(toml.read_text(encoding="utf-8"))
        files = sorted(p.name for p in toml.parent.iterdir() if p.is_file() and p.name != "sample.toml")
        if not files:
            continue
        samples.append({"id": toml.parent.name, "title": meta["title"], "prompt": meta["prompt"], "files": files})
    return samples


class WorkspaceLiveSession(LiveSession):
    """A live session: one agent with a workspace container under the session folder."""

    idle_s = SESSION_IDLE_S

    def __init__(self, id: str, root: Path, on_cost: Callable[[str, float], None], continued_from: str | None,
                 owner: str = DEMO):
        self.continued_from, self.owner = continued_from, owner  # before session.started is written
        super().__init__(id, root, PROFILE.name, PROFILE.max_budget_usd, on_cost)
        self.inputs = self.dir / "workspace" / "inputs"

    def _started_data(self, profile: str, budget_usd: float) -> dict:
        return {**super()._started_data(profile, budget_usd), "continued_from": self.continued_from,
                "owner": self.owner}

    @classmethod
    async def start(cls, id: str, root: Path, on_cost: Callable[[str, float], None], repo: Path,
                    quantum: QuantumConfig, workspace_label: str, render_for: Callable[[str], Render] | None = None,
                    seed_from: Path | None = None, client_factory=ClaudeSDKClient, owner: str = DEMO,
                    api_key: str | None = None) -> "WorkspaceLiveSession":
        self = cls(id, root, on_cost, seed_from.name if seed_from is not None else None, owner)
        seed = ""
        if seed_from is not None:
            try:
                await asyncio.to_thread(seed_workspace, seed_from / "workspace", self.dir / "workspace")
                seed = continuation_summary(EventLog.load(seed_from / "events.jsonl").events)
            except Exception:
                traceback.print_exc()
                shutil.rmtree(self.dir, ignore_errors=True)  # the id was never handed out
                raise Unavailable(self.unavailable) from None
        self._eng = WorkspaceSession(self.dir, self._on_event, repo, quantum, id, workspace_label,
                                     render=render_for(id) if render_for else None, seed=seed,
                                     max_budget_usd=self.budget_usd, client_factory=client_factory,
                                     api_key=api_key)
        await self._launch()
        return self

    @property
    def store(self) -> ArtifactStore:
        return self._eng.store

    @property
    def workspace(self):
        return self._eng.workspace

    async def tick(self, now: float) -> None:
        """Stop the container once it has been idle a while; the files stay and the next tool call restarts it."""
        if self.busy:
            return
        try:
            await asyncio.to_thread(self._eng.workspace.stop_if_idle, now)
        except Exception:  # one session's container must not stop the sweep of the others
            traceback.print_exc()


def _filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._") or "output"


def _attachment(name: str) -> str:
    return f'attachment; filename="{_filename(name)}"'


def _listing(area: Path) -> list[tuple[str, int]]:
    """Regular files under a real directory, never following a symlink."""
    if not _real_dir(area):
        return []
    found = []
    for dirpath, _, names in os.walk(area):  # never descends into a symlinked directory
        for name in names:
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError:  # removed while walking
                continue
            if stat.S_ISREG(info.st_mode):
                found.append((os.path.relpath(path, area), info.st_size))
            if len(found) >= MAX_LISTED:
                return sorted(found)
    return sorted(found)


def session_router(settings: Settings, registry: Registry) -> APIRouter:
    api = APIRouter(prefix="/api")  # Guard has already checked the login cookie

    def folder(id: str, owner: str) -> Path:
        if registry.get(id, owner) is None:
            raise HTTPException(404, NO_SESSION)
        return registry.root / id

    def store_for(id: str, owner: str) -> ArtifactStore:
        s = registry.get(id, owner)
        if s is None:
            raise HTTPException(404, NO_SESSION)
        if isinstance(s, WorkspaceLiveSession):  # one store per running session, since it numbers what it adds
            return s.store
        return ArtifactStore(registry.root / id / "artifacts", f"/api/sessions/{id}/artifacts")

    def artifact(id: str, aid: str, owner: str):
        store = store_for(id, owner)
        a = store.get(aid)
        if a is None:
            raise HTTPException(404, "There is no output by that id.")
        return store, a

    def served(path: Path, media_type: str, headers: dict | None = None) -> FileResponse:
        if not path.is_file():
            raise HTTPException(404, "There is no file by that name.")
        return FileResponse(path, media_type=media_type,
                            headers={"Content-Security-Policy": FILE_CSP, **(headers or {})})

    @api.get("/history")
    async def list_history(offset: int = 0, limit: int = 20, owner: str = Depends(request_owner)):
        listed = []
        for h in await asyncio.to_thread(history, registry.root):
            if h.pop("owner") != owner:  # the renderer's owner is nobody's, so it sees none
                continue
            s = registry.sessions.get(h["id"])
            live = isinstance(s, LiveSession) and not s.log.closed
            if not (h.pop("replied") or live and h["asked"]):
                continue
            del h["asked"]
            h.update(closed=not live, status="running" if live and (s.busy or h["run"] is not None) else "open" if live else "ended",
                     run=h["run"] if live else None)
            listed.append(h)
        offset, limit = max(offset, 0), min(max(limit, 1), HISTORY_MAX)
        return listed[offset:offset + limit]

    @api.get("/samples")
    async def samples():
        return load_samples(SAMPLES_DIR)

    @api.get("/samples/{sample}/{name}")
    async def sample_file(sample: str, name: str):
        found = next((s for s in load_samples(SAMPLES_DIR) if s["id"] == sample), None)
        if found is None or name not in found["files"]:
            raise HTTPException(404, "There is no sample file by that name.")
        return FileResponse(SAMPLES_DIR / sample / name, media_type="application/octet-stream",
                            headers={"Content-Disposition": _attachment(name)})

    @api.post("/sessions/{id}/stop", status_code=202)
    async def stop(id: str, owner: str = Depends(request_owner)):
        s = registry.get(id, owner)
        if s is None:
            raise HTTPException(404, NO_SESSION)
        if not isinstance(s, WorkspaceLiveSession):  # a session read back from disk
            raise HTTPException(409, NOT_WORKING)
        try:
            await s.stop()
        except NotWorking as e:
            raise HTTPException(409, str(e)) from None

    @api.get("/sessions/{id}/artifacts")
    async def artifacts(id: str, owner: str = Depends(request_owner)):
        store = store_for(id, owner)
        return [store.event_data(a) for a in store.records()]

    @api.get("/sessions/{id}/artifacts/{aid}")
    async def artifact_file(id: str, aid: str, download: bool = False, owner: str = Depends(request_owner)):
        store, a = artifact(id, aid, owner)
        ext = a.name.rsplit(".", 1)[-1]
        headers = {}
        media_type = a.media_type
        if a.type == "html":  # html renders only through the frame route
            media_type, download = "application/octet-stream", True
        if download:
            headers["Content-Disposition"] = _attachment(f"{_filename(a.title)}.{ext}")
        return served(store.path(a), media_type, headers)

    @api.get("/sessions/{id}/artifacts/{aid}/pages/{n}")
    async def artifact_page(id: str, aid: str, n: int, owner: str = Depends(request_owner)):
        store, a = artifact(id, aid, owner)
        if not (a.previews and 1 <= n <= int(a.previews.get("pages") or 0)):
            raise HTTPException(404, "There is no preview by that name.")
        return served(store.page_path(a, n), "image/png")

    @api.get("/sessions/{id}/artifacts/{aid}/sheets")
    async def artifact_sheets(id: str, aid: str, owner: str = Depends(request_owner)):
        store, a = artifact(id, aid, owner)
        if not (a.previews and a.previews.get("sheets")):
            raise HTTPException(404, "There is no preview by that name.")
        return served(store.sheets_path(a), "application/json")

    @api.get("/sessions/{id}/artifacts/{aid}/frame")
    async def artifact_frame(id: str, aid: str, owner: str = Depends(request_owner)):
        store, a = artifact(id, aid, owner)
        if a.type != "html":
            raise HTTPException(404, "Only html outputs open in a frame.")
        return FileResponse(store.path(a), media_type="text/html; charset=utf-8",
                            headers={"Content-Security-Policy": FRAME_CSP})

    @api.get("/sessions/{id}/files")
    async def files(id: str, owner: str = Depends(request_owner)):
        ws = folder(id, owner) / "workspace"
        listed = {area: await asyncio.to_thread(_listing, ws / area) for area in SEED_AREAS}
        return {"inputs": [{"name": p, "bytes": n} for p, n in listed["inputs"]],
                "outputs": [{"path": p, "bytes": n} for p, n in listed["outputs"]],
                "work": [{"path": p, "bytes": n} for p, n in listed["work"]]}

    @api.get("/sessions/{id}/files/{area}/{path:path}")
    async def workspace_file(id: str, area: str, path: str, owner: str = Depends(request_owner)):
        ws = folder(id, owner) / "workspace"
        if area not in SEED_AREAS or not _real_dir(ws / area):
            raise HTTPException(404, "There is no file at that path.")
        try:
            data = await asyncio.to_thread(confined_open, ws, f"{area}/{path}", MAX_DOWNLOAD_BYTES)
        except ToolError as e:  # its sentence names only /workspace paths
            raise HTTPException(404, str(e)) from None
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": _attachment(Path(path).name),
                                 "Content-Security-Policy": FILE_CSP})

    @api.get("/sessions/{id}/inputs/{name}/preview")
    async def input_preview(id: str, name: str, owner: str = Depends(request_owner)):
        root = folder(id, owner)
        s = registry.get(id, owner)
        # only a running session's container makes previews; an ended one is never started again for this
        live = isinstance(s, WorkspaceLiveSession) and not s.log.closed and not s.ended
        try:
            meta = await asyncio.to_thread(make_input_preview, root, name, s.workspace if live else None)
        except ToolError:
            raise HTTPException(404, NO_FILE) from None
        base = f"/api/sessions/{id}"
        part = f"{base}/previews/{meta['key']}"
        found = meta["previews"] or {}
        if found.get("pages"):
            previews = {"pages": [f"{part}/page-{n}.png" for n in range(1, found["pages"] + 1)],
                        "total_pages": found.get("total", found["pages"])}
        elif found.get("sheets"):
            previews = {"sheets": f"{part}/sheets.json"}
        elif found.get("text"):
            previews = {"text": f"{part}/text.txt", "cut": bool(found.get("cut"))}
        else:
            previews = None
        return {"format": meta["format"], "bytes": meta["bytes"], "previews": previews,
                "downloadUrl": f"{base}/files/inputs/{quote(name)}"}

    @api.get("/sessions/{id}/previews/{key}/{part}")
    async def preview_part(id: str, key: str, part: str, owner: str = Depends(request_owner)):
        if not PREVIEW_KEY.fullmatch(key) or not INPUT_PARTS.fullmatch(part):
            raise HTTPException(404, NO_FILE)
        return served(folder(id, owner) / INPUT_PREVIEWS / key / part, PART_TYPES[part.rsplit(".", 1)[1]])

    @api.get("/sessions/{id}/quantum/{job_id}")
    async def quantum_record(id: str, job_id: str, owner: str = Depends(request_owner)):
        quantum = folder(id, owner) / "workspace" / "quantum"
        if not JOB_ID.fullmatch(job_id) or not _real_dir(quantum):
            raise HTTPException(404, NO_RECORD)
        try:
            data = await asyncio.to_thread(confined_open, quantum.parent, f"quantum/{job_id}.json", MAX_RECORD_BYTES)
            view = record_view(json.loads(data))
        except (ToolError, ValueError):  # missing, refused, or not JSON
            view = None
        if view is None:
            raise HTTPException(404, NO_RECORD)
        return view

    return api
