"""Web sessions: each owns an append-only event log that browsers follow. A live session drives one agent session; a
finished session is a log read back from disk.

Ending a live session while the agent works interrupts the turn and books the total its result reports. When no
result arrives in time, it books an estimate made of parts that are each an upper bound, never more than the rest of
the session's budget. The tokens reported so far are the largest counts seen for each call, priced at list rates or
above, with every cache write at the one-hour rate and cache reads at 0.40, and the sum is multiplied by 1.5. At most
one call is in flight with nothing reported, because the main agent waits on the verifier and only one sub-agent runs
at a time. Its output cannot pass the model's maximum, and its input is the previous call's context and output plus the
new tool results and message (each tool result clipped to 30,000 characters), allowed 100,000 tokens and priced as if
every token were a cache write, at the rates of the model the session runs. A session or call whose model has no price
books the rest of the budget. A fixed allowance covers a verifier call whose usage the CLI does not forward. The
residual risks are a verifier call whose usage is not forwarded and that costs more than $1.00, or a call whose new
input passes 100,000 tokens; either would be under-booked."""
import asyncio
import json
import os
import re
import secrets
import shutil
import time
import traceback
from collections import deque
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from qfit.agent import session
from qfit.agent.events import AgentEvent, to_json
from qfit.web.guard import DEMO, RENDER, SpendLedger

SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{12}$")  # what secrets.token_urlsafe(9) produces
IDLE_LIVE_S = 1200
DELTA_INTERVAL_S = 0.05  # streamed text fragments are joined and sent to viewers at most this often
ENDED_GRACE_S = 60  # an ended live session stays open this long, so its viewer sees why it ended
MAX_SESSION_BYTES = 1_000_000_000  # everything under root/id/: uploads, work/in and the sandbox's work/out
UNAVAILABLE = "A new session cannot start on this server right now. Try again in a few minutes."
NO_SESSION = "There is no session by that id."
CONTINUE_HINT = "Choose Continue in a new session to carry on from it."
NOT_WORKING = "The agent is not working right now."
END_WAIT_S = 10  # how long ending a session waits for the interrupted turn's result
ESTIMATE_FACTOR = 1.5
VERIFIER_ALLOWANCE_USD = 1.00


class Busy(Exception):
    pass


class Ended(Exception):
    pass


class Conflict(Exception):
    pass


class Unavailable(Exception):
    pass


class NotWorking(Exception):
    pass


def new_id() -> str:
    return secrets.token_urlsafe(9)


def _web(type: str, data: dict, agent: str = "web") -> dict:
    return {"type": type, "at": time.time(), "agent": agent, "data": data}


class EventLog:
    """Events in order, mirrored to a JSONL file when path is set, and ephemeral events that only the followers
    present at the time see. Use it from the event loop thread only."""

    def __init__(self, path: Path | None):
        self.path = path
        self.events: list[dict] = []
        self.closed = False
        self.followers = 0
        self._ephemeral: list[deque] = []  # per running follower: (len(events) when published, event)
        # A synchronous append cannot take a Condition's lock to notify, so each change sets this event and replaces
        # it; a follower re-reads events after every wake-up.
        self._changed = asyncio.Event()

    @classmethod
    def load(cls, path: Path) -> "EventLog":
        log = cls(None)
        for line in Path(path).read_text().splitlines():
            try:
                log.events.append(json.loads(line))
            except json.JSONDecodeError:  # a line cut short when the server stopped mid-write
                continue
        log.closed = True
        return log

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def append(self, e: dict) -> int:
        if self.path is not None:
            with open(self.path, "a") as f:
                f.write(json.dumps(e) + "\n")
        self.events.append(e)
        self._wake()
        return len(self.events) - 1

    def publish(self, e: dict) -> None:
        """Delivers e to the current followers, in place among the logged events, without storing it."""
        if self.closed:
            return
        for pending in self._ephemeral:
            pending.append((len(self.events), e))
        self._wake()

    def close(self) -> None:
        self.closed = True
        self._wake()

    async def follow(self, start: int) -> AsyncIterator[tuple[int | None, dict]]:
        """The stored events from start, then each new one, until the log is closed. Ephemeral events published
        meanwhile come with index None, after the logged events that came before them."""
        i = max(start, 0)
        pending: deque = deque()
        self._ephemeral.append(pending)
        self.followers += 1
        try:
            while True:
                if pending and pending[0][0] <= i:
                    yield None, pending.popleft()[1]
                elif i < len(self.events):
                    yield i, self.events[i]
                    i += 1
                elif self.closed:
                    return
                else:
                    await self._changed.wait()
        finally:
            self.followers -= 1
            self._ephemeral = [p for p in self._ephemeral if p is not pending]


_CLOSE = object()


class LiveSession:
    """One agent session driven by a single owner task, because ClaudeSDKClient must connect, query and disconnect in
    the same task. Subclasses set _eng and call _launch. Times are time.monotonic()."""

    mode = "live"
    owner = DEMO
    idle_s = IDLE_LIVE_S
    unavailable = UNAVAILABLE
    after_end = CONTINUE_HINT  # what the viewer can do once the session can take no more messages

    def __init__(self, id: str, root: Path, profile: str, budget_usd: float, on_cost: Callable[[str, float], None]):
        self.id, self.dir, self.on_cost = id, Path(root) / id, on_cost
        self.workdir = self.dir / "work"
        self.inputs = self.workdir / "in"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log = EventLog(self.dir / "events.jsonl")
        self.budget_usd = budget_usd
        self.cost_usd = 0.0
        self.busy = False
        self._eng: session.AgentSession | None = None
        self._ended: str | None = None
        self._close_reason: str | None = None  # set by the first close()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._closer: asyncio.Task | None = None  # holds the close a full disk started
        self._ender: asyncio.Task | None = None  # ends a running turn for close(), even if that close is cancelled
        self._active = time.monotonic()
        self.ended_at: float | None = None  # when a sweep first saw the session ended
        self._delta: dict | None = None  # streamed text not yet sent to viewers
        self._delta_timer: asyncio.TimerHandle | None = None
        self.log.append(_web("session.started", self._started_data(profile, budget_usd)))

    def _started_data(self, profile: str, budget_usd: float) -> dict:
        return {"mode": self.mode, "profile": profile, "budget_usd": budget_usd}

    async def _launch(self) -> None:
        """Start the owner task and wait until the agent has connected; a failed start removes the session's
        folder and raises Unavailable."""
        started = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._own(started))
        try:
            ok = await started
        except asyncio.CancelledError:  # the caller gave up: disconnect whatever the owner has connected
            self._task.cancel()
            await asyncio.wait({self._task})
            ok = False
            raise
        finally:
            if not ok:
                await asyncio.wait({self._task})
                shutil.rmtree(self.dir, ignore_errors=True)  # the id was never handed out
        if not ok:
            raise Unavailable(self.unavailable)

    @property
    def ended(self) -> str | None:
        return self._eng.ended or self._ended

    @property
    def last_activity(self) -> float:
        return self._active

    @last_activity.setter
    def last_activity(self, t: float) -> None:
        self._active = t

    def _on_event(self, e: AgentEvent) -> None:
        if e.type == "agent.delta":
            self._buffer_delta(e)
            return
        self._flush_delta()
        logged = json.loads(to_json(e))
        if e.type == "session.finished" and self._close_reason is not None:
            logged["data"].pop("stopped", None)  # the session is closing, so the turn was not stopped by the viewer
        self.log.append(logged)
        total = e.data.get("total_cost_usd") if e.type == "session.cost" else None
        if total is not None and total > self.cost_usd:  # the session's running total: only the increase is new
            self._book(total)

    def _buffer_delta(self, e: AgentEvent) -> None:
        """Joins fragments of one text block, so viewers get a few updates a second rather than one per token."""
        if self._delta is not None and self._delta["data"]["index"] != e.data["index"]:
            self._flush_delta()
        if self._delta is None:
            self._delta = json.loads(to_json(e))
            self._delta_timer = asyncio.get_running_loop().call_later(DELTA_INTERVAL_S, self._flush_delta)
        else:
            self._delta["data"]["text"] += e.data["text"]

    def _flush_delta(self) -> None:
        if self._delta_timer is not None:
            self._delta_timer.cancel()
            self._delta_timer = None
        if self._delta is not None:
            self.log.publish(self._delta)
            self._delta = None

    def end_estimate(self) -> float:
        """An upper bound on the session's spend when its turn ends without a cost report; see the module docstring."""
        spend, in_flight = self._eng.turn_spend_usd, self._eng.in_flight_usd
        if spend is None or in_flight is None:
            return self.budget_usd
        return min(self.budget_usd, self.cost_usd + ESTIMATE_FACTOR * spend + in_flight + VERIFIER_ALLOWANCE_USD)

    def _book(self, total: float) -> None:
        delta, self.cost_usd = total - self.cost_usd, total
        try:
            self.on_cost(self.id, delta)
        except Exception:  # a failing ledger must not take the session down with it
            traceback.print_exc()

    async def _own(self, started: asyncio.Future) -> None:
        try:
            try:
                await self._eng.start()
            except Exception:  # the message names environment variables or host paths, so only the log sees it
                traceback.print_exc()
                started.set_result(False)
                return
            started.set_result(True)
            while (item := await self._queue.get()) is not _CLOSE:
                await self._turn(*item)
        except asyncio.CancelledError:
            if self._close_reason is None:
                raise
            asyncio.current_task().uncancel()  # close() ended the turn; the agent session still has to close
        finally:
            # first, so a send is refused and a close does not cancel this clean-up
            self._ended = self._ended or "error"
            self.busy = False  # a cancelled or crashed turn never cleared it
            try:
                await self._eng.close()
            except Exception:
                traceback.print_exc()
            finally:  # even when the close itself is cancelled
                # after the agent session has delivered its last event, so nothing can follow session.closed
                if not self.log.closed:
                    self._flush_delta()
                    self.log.append(_web("session.closed", {"reason": self._close_reason or "error"}))
                    self.log.close()

    async def _turn(self, text: str, files: list[Path]) -> None:
        reports, turns = self._eng.cost_reports, self._eng._turns
        try:
            await self._eng.send(text, files)
        except Exception as e:
            if not isinstance(e, session.AttachError):  # its sentence names only the file
                traceback.print_exc()
            self._ended = "error"
            # through the agent session's own event queue, so it lands after the events this turn already emitted
            self._eng._error({"message": str(e) if isinstance(e, session.AttachError)
                              else f"The turn failed with an unexpected {type(e).__name__}."})
        finally:
            # A turn that reached the model but ended without a cost report may still have spent. When the session
            # was ended (End, idle, server stop) the estimate is booked, even when the interrupt End sent stopped the
            # turn; a failed turn may have spent up to the cap, so the rest of the budget is. A turn the viewer
            # stopped ended cleanly, so without a report the last total stands.
            if (self._eng._turns > turns and self._eng.cost_reports == reports
                    and (self._close_reason is not None or not self._eng.last_turn_stopped)):
                total = self.end_estimate() if self._close_reason is not None else self.budget_usd
                if total > self.cost_usd:
                    self._book(total)
        if await asyncio.to_thread(self.disk_bytes) > MAX_SESSION_BYTES:
            self._ended = self._ended or "file space used up"
            self._closer = asyncio.create_task(self.close("file space used up"))
        self.busy = False

    async def send(self, text: str, files: list[Path]) -> None:
        if self.busy:
            raise Busy("The agent is still working on your last message.")
        if self.ended:
            raise Ended(f"This session has ended ({self.ended}). {self.after_end}")
        if self.cost_usd >= self.budget_usd:
            raise Ended(f"This session reached its spending limit of ${self.budget_usd:.2f}. {self.after_end}")
        inp = self.inputs
        names = [Path(f).name for f in files]
        for f, name in zip(files, names):
            if names.count(name) > 1 or os.path.lexists(inp / name) and not session._same(f, inp / name):
                raise Conflict(f"A file named {name} is already in the session; rename it and attach it again.")
        self._active = time.monotonic()
        self.log.append(_web("user.message", {"text": text, "files": names}, agent="user"))
        self.busy = True
        self._queue.put_nowait((text, files))

    async def stop(self) -> None:
        """Stop the running turn; the session then takes the next message."""
        if not (self.busy and await self._eng.interrupt()):
            raise NotWorking(NOT_WORKING)

    async def close(self, reason: str) -> None:
        if self._close_reason is None:
            self._close_reason = reason
            self._ended = self._ended or reason
            self._queue.put_nowait(_CLOSE)
            if self.busy and not self._task.done():
                self._ender = asyncio.create_task(self._end_turn())
        await asyncio.wait({self._task})  # the owner closes the log; its failure is logged, never raised here
        if not self._task.cancelled() and self._task.exception() is not None:
            traceback.print_exception(self._task.exception())

    async def _end_turn(self) -> None:
        """Interrupt the running turn so it ends with its cost report, and cancel it if it is still running after
        END_WAIT_S."""
        deadline = time.monotonic() + END_WAIT_S
        try:
            await asyncio.wait_for(self._eng.interrupt(), END_WAIT_S)  # a hung CLI may never answer it
        except TimeoutError:
            pass
        await asyncio.wait({self._task}, timeout=max(deadline - time.monotonic(), 0))
        if self.busy and not self._task.done():
            self._task.cancel()  # the agent session then ends with reason "cancelled"

    async def tick(self, now: float) -> None:
        """Housekeeping on each sweep while the session is open."""

    def disk_bytes(self) -> int:
        """The space the session's folder takes on disk. Every entry counts by its allocated blocks, directories and
        links included, so millions of tiny files or empty directories use up the cap as well as one large file."""
        total = 0
        for dirpath, dirnames, filenames in os.walk(self.dir):  # never descends into a symlinked directory
            for name in dirnames + filenames:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_blocks * 512
                except OSError:  # removed while walking
                    pass
        return total


class FinishedSession:
    """A session from before the server restarted, read back from its event log."""

    mode = "finished"
    busy = False

    def __init__(self, id: str, log: EventLog):
        self.id, self.log = id, log
        self.after_end = CONTINUE_HINT
        if not log.events or log.events[-1].get("type") != "session.closed":
            log.append(_web("session.closed", {"reason": "server restarted"}))  # in memory only

    async def send(self, text: str, files: list[Path]) -> None:
        raise Ended(f"This session has ended. {self.after_end}")

    async def close(self, reason: str) -> None:
        pass


def session_owner(s) -> str:
    """Whose session it is: a live session's owner, else the owner its log started with; logs from before owners
    belong to the demo."""
    if isinstance(s, LiveSession):
        return s.owner
    first = s.log.events[0] if s.log.events else {}
    return first.get("data", {}).get("owner", DEMO)


class Registry:
    """The open sessions under root, one directory per session id. Times are time.monotonic()."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.sessions: dict[str, LiveSession] = {}

    def get(self, id, owner: str) -> LiveSession | FinishedSession | None:
        """The session by that id, or None when there is none or it belongs to someone other than owner; the
        renderer's owner sees every session."""
        if not isinstance(id, str) or not SESSION_ID.fullmatch(id):  # before any path is built from it
            return None
        if id in self.sessions:
            s = self.sessions[id]
        else:
            path = self.root / id / "events.jsonl"
            if not path.exists():
                return None
            s = FinishedSession(id, EventLog.load(path))
        return s if owner == RENDER or session_owner(s) == owner else None

    def settle(self, ledger_for: Callable[[str], SpendLedger]) -> None:
        """Books the rest of the budget of each live session the server stopped in the middle of a turn, since a kill
        books nothing for that turn, and closes its log on disk so it is booked once. Each owner's spend goes to the
        ledger ledger_for gives for it."""
        for path in sorted(self.root.glob("*/events.jsonl")):
            events = EventLog.load(path).events
            if not events or events[0].get("type") != "session.started" or events[0]["data"].get("mode") != "live":
                continue
            turns = [e["type"] for e in events if e.get("type") in ("user.message", "session.finished", "session.error",
                                                                     "session.closed")]
            if not turns or turns[-1] != "user.message":
                continue
            id = path.parent.name
            ledger = ledger_for(events[0]["data"].get("owner", DEMO))
            rest = float(events[0]["data"].get("budget_usd", 0)) - ledger.booked(id)
            if rest > 0:
                ledger.add(id, rest)
            with open(path, "a") as f:
                f.write(json.dumps(_web("session.closed", {"reason": "server restarted"})) + "\n")

    async def sweep(self, now: float) -> None:
        for id, s in list(self.sessions.items()):
            if s.log.followers or s.busy:  # a long turn is never closed as idle
                s.last_activity = now
            if not s.log.closed:
                if s.ended and s.ended_at is None:
                    s.ended_at = now
                # Checked after each turn and on every sweep (60 s), so one 60-second sandbox run can overshoot by
                # its write rate; a size-limited mount for work/out would make it exact.
                if await asyncio.to_thread(s.disk_bytes) > MAX_SESSION_BYTES:
                    await s.close("file space used up")
                elif s.ended_at is not None and now - s.ended_at >= ENDED_GRACE_S:
                    await s.close("session ended")
                if not s.log.closed:
                    await s.tick(now)
            if now - s.last_activity > s.idle_s:
                await s.close("idle")
                self.sessions.pop(id, None)

    async def close_all(self) -> None:
        for id, s in list(self.sessions.items()):
            await s.close("server stopped")
            self.sessions.pop(id, None)
