"""A Claude Agent SDK session isolated from the host's Claude setup."""
import asyncio
import filecmp
import itertools
import os
import shutil
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import anyio
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ClaudeSDKError, ResultMessage,
                              StreamEvent, SystemMessage)

from qfit.agent.config import MAX_OUTPUT_TOKENS, PRICES_PER_MTOK, load_keys  # noqa: F401  (orchestrator.py reads session.load_keys)
from qfit.agent.events import ORCHESTRATOR, AgentEvent, EventBus, Translator

ABORTED = ("aborted_streaming", "aborted_tools")  # terminal reasons of a turn ended by interrupt()
DISALLOWED_TOOLS = ["Bash", "Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "WebFetch", "WebSearch",
                    "NotebookEdit", "TodoWrite", "Skill", "ToolSearch", "SendMessage", "Monitor", "TaskStop",
                    "AskUserQuestion", "Agent(fork)"]
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
NEW_INPUT_TOKENS = 100_000  # what one call may add to the previous call's context: tool results and a message


def isolated_env(keys: dict[str, str], config_dir: Path) -> dict[str, str]:
    return {
        "ANTHROPIC_API_KEY": keys["ANTHROPIC_API_KEY"],
        "CLAUDE_CONFIG_DIR": str(config_dir),
        # subagents and long tool calls run in the foreground, so each turn ends with one ResultMessage
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
        "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1",
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "1",  # the orchestrator delegates one task at a time
    }


def _end_reason(message: ResultMessage) -> str:
    # an API error on the last call reports subtype "success" with is_error set
    return message.subtype if message.subtype != "success" else message.terminal_reason or "api_error"


class AttachError(ValueError):
    """An attached file was refused; the message names only the file, so the client may see it."""


def _same(a: Path, b: Path) -> bool:
    """True when b is a regular file with a's exact bytes, such as a file attached a second time."""
    try:
        return not os.path.islink(b) and filecmp.cmp(a, b, shallow=False)
    except (OSError, ValueError):
        return False


class AgentSession:
    """Start, then send messages one turn at a time; every event reaches on_event in order. Subclasses supply the
    options the client connects with."""

    def __init__(self, workdir: Path, inputs: Path, on_event: Callable[[AgentEvent], None],
                 max_budget_usd: float | None,
                 client_factory: Callable[[ClaudeAgentOptions], ClaudeSDKClient] = ClaudeSDKClient):
        self.workdir, self.inputs, self.max_budget_usd = Path(workdir), Path(inputs), max_budget_usd
        self.client_factory = client_factory
        self._bus = EventBus(on_event)
        self._translator = Translator()
        self._client: ClaudeSDKClient | None = None
        self.model: str | None = None  # the model the session's options name, once it starts
        self._config_dir: Path | None = None
        self._cost: float = 0.0
        self.cost_reports = 0  # results that carried the session's running total
        self._turns = 0
        self._turn_lock = asyncio.Lock()
        self.init_data: dict | None = None
        self.ended: str | None = None
        self._in_turn = False  # from just before the query until the turn's result
        self._stop_asked = False  # a stop was asked for in this turn
        self._stop_sent = False  # the interrupt for it went out, or is going out
        self.last_turn_stopped = False
        self._usage: dict[str, tuple[str | None, dict[str, int]]] = {}  # this turn: message id -> (model, counts)
        self._streaming: dict[str | None, str] = {}  # the message started last on each stream, by parent tool use
        self._unnamed = itertools.count()  # keys for messages that arrive without an id
        self.largest_call_input = 0  # input, cache and output tokens of the session's biggest call

    @property
    def config_dir(self) -> Path | None:
        return self._config_dir

    @property
    def cost_usd(self) -> float:
        return self._cost

    def _note_usage(self, message) -> None:
        """Keeps, per message, the largest count reported so far for each kind of token."""
        key = model = usage = None
        if isinstance(message, AssistantMessage) and message.usage:
            key, model, usage = message.message_id or f"unnamed-{next(self._unnamed)}", message.model, message.usage
        elif isinstance(message, StreamEvent) and message.event.get("type") == "message_start":
            started = message.event.get("message") or {}
            key = self._streaming[message.parent_tool_use_id] = started.get("id") or f"unnamed-{next(self._unnamed)}"
            model, usage = started.get("model"), started.get("usage")
        elif isinstance(message, StreamEvent) and message.event.get("type") == "message_delta":
            key, usage = self._streaming.get(message.parent_tool_use_id), message.event.get("usage")
        if not key or not usage:
            return
        known, counts = self._usage.get(key, (None, dict.fromkeys(USAGE_KEYS, 0)))
        for k in USAGE_KEYS:
            counts[k] = max(counts[k], usage.get(k) or 0)
        self._usage[key] = (known or model, counts)
        self.largest_call_input = max(self.largest_call_input, sum(counts.values()))

    @property
    def turn_spend_usd(self) -> float | None:
        """This turn's reported tokens at list prices; None when a message that used tokens has no price."""
        total = 0.0
        for model, c in self._usage.values():
            if not any(c.values()):  # such as the placeholder message an interrupted call leaves
                continue
            if model not in PRICES_PER_MTOK:
                return None
            p = PRICES_PER_MTOK[model]
            total += (c["input_tokens"] * p["input"] + c["output_tokens"] * p["output"]
                      + c["cache_creation_input_tokens"] * p["cache_write"]
                      + c["cache_read_input_tokens"] * p["cache_read"]) / 1e6
        return total

    @property
    def in_flight_usd(self) -> float | None:
        """The most one call with nothing reported yet can cost: the biggest context so far plus new input, all at the
        cache-write rate, and the model's maximum output. None when the session's model has no price."""
        p = PRICES_PER_MTOK.get(self.model)
        if p is None:
            return None
        return ((self.largest_call_input + NEW_INPUT_TOKENS) * p["cache_write"] + MAX_OUTPUT_TOKENS * p["output"]) / 1e6

    def _new_config_dir(self) -> Path:
        self._config_dir = Path(tempfile.mkdtemp(prefix="qfit-claude-"))  # mode 700
        return self._config_dir

    async def _connect_options(self) -> ClaudeAgentOptions:
        raise NotImplementedError

    def _first_message(self, text: str) -> str:
        """The first turn's text; subclasses may put context in front of it."""
        return text

    async def start(self) -> None:
        self._bus.start()  # first, so close() works after any failure below
        options = await self._connect_options()
        self.model = options.model
        inherited = sorted(k for k in os.environ if k not in options.env and k != "CLAUDECODE"  # the SDK drops it
                           and (k.startswith(("ANTHROPIC_", "CLAUDE")) or k == "NODE_OPTIONS"))
        if inherited:  # the SDK passes the whole process environment to Claude Code
            raise RuntimeError(f"Unset {', '.join(inherited)} before starting a session; they would change how "
                               "Claude Code runs.")
        self._client = self.client_factory(options)
        await self._client.connect()

    def _error(self, data: dict) -> None:
        self._bus.emit(AgentEvent("session.error", time.time(), ORCHESTRATOR, data))

    def _attach(self, files: list[Path]) -> list[str]:
        """Copy the files into the inputs folder under their own names. Raises AttachError, naming only the file, if
        a name is not a plain file name, is taken by a different file, or the copy fails; nothing is left half
        attached."""
        inp = self.inputs
        names = [Path(f).name for f in files]
        new = []
        for f, name in zip(files, names):
            if name in ("", ".", ".."):
                raise AttachError(f"{name!r} is not a plain file name.")
            # exists is False for names the OS rejects; the copy below reports those
            if names.count(name) > 1 or os.path.exists(inp / name) and not _same(f, inp / name):
                raise AttachError(f"A file named {name} is already in the session; rename it and attach it again.")
            if not os.path.exists(inp / name):  # an identical file already there counts as attached
                new.append((f, name))
        copied = []
        try:
            for f, name in new:
                # exclusive create never follows or replaces whatever sits at the destination, a symlink included
                with open(f, "rb") as src, open(inp / name, "xb") as dst:
                    copied.append(inp / name)
                    shutil.copyfileobj(src, dst)
        except (OSError, ValueError):  # ValueError: a NUL byte in the name
            for c in copied:
                c.unlink(missing_ok=True)
            raise AttachError(f"Could not read {name}.") from None
        return names

    async def send(self, text: str, files: list[Path] = []) -> None:
        """One turn. Turns run one at a time; a second send waits for the running one to finish."""
        if self._client is None:
            raise RuntimeError("Call start() before send().")
        async with self._turn_lock:
            if self.ended:
                self._error({"message": f"The session has ended ({self.ended}); start a new session."})
                return
            names = self._attach(files)
            if names or not self._turns:
                text += "\n\nThe session's files: " + ", ".join(
                    f"{n} (attached with this message)" if n in names else n
                    for n in sorted(os.listdir(self.inputs)))
            if not self._turns:
                text = self._first_message(text)
            self._turns += 1
            errored = False
            self._stop_asked = self._stop_sent = self.last_turn_stopped = False
            self._usage, self._streaming = {}, {}
            self._in_turn = True
            try:
                await self._client.query(text)
                async for message in self._client.receive_response():
                    self._note_usage(message)
                    stopped = False
                    if isinstance(message, SystemMessage) and message.subtype == "init" and self.init_data is None:
                        self.init_data = message.data
                    elif isinstance(message, ResultMessage):
                        self._in_turn = False
                        stopped = self._stop_asked and message.terminal_reason in ABORTED
                        self.last_turn_stopped = stopped
                        if message.total_cost_usd is not None:
                            self._cost = message.total_cost_usd  # the session's running total, not this turn's
                            self.cost_reports += 1
                        if message.is_error and not stopped:
                            self.ended = _end_reason(message)
                    for e in self._translator.translate(message, stopped=stopped):
                        errored |= e.type == "session.error"
                        self._bus.emit(e)
            except asyncio.CancelledError:  # what is left of this turn would be read as the next turn's reply
                self.ended = self.ended or "cancelled"
                raise
            except (ClaudeSDKError, anyio.ClosedResourceError) as e:  # the second when close() ends a running turn
                if isinstance(e, anyio.ClosedResourceError):  # expected when close() ends a running turn
                    print("The running turn ended because the session closed.", file=sys.stderr)
                else:
                    traceback.print_exc()  # the message can carry host details, so only the log sees it
                subtype = getattr(e, "subtype", None)
                self.ended = self.ended or subtype or type(e).__name__
                if not errored:
                    self._error({"subtype": subtype,
                                 "message": f"The session failed with an unexpected {type(e).__name__}."})
            finally:
                self._in_turn = False

    async def interrupt(self) -> bool:
        """Stop the running turn: True once the interrupt is sent, including by an earlier call in this turn. Tool
        calls already running finish first, and the turn then ends as a stopped turn, not the session. False outside
        a turn, or when the interrupt could not be sent."""
        if not self._in_turn:
            return False
        self._stop_asked = True
        if self._stop_sent:
            return True
        self._stop_sent = True
        try:
            await self._client.interrupt()
        except Exception:  # the SDK raises a bare Exception when the control request fails or times out
            traceback.print_exc()
            self._stop_sent = False
            return False
        return True

    async def close(self) -> None:
        try:
            if self._client:
                await self._client.disconnect()
        finally:
            try:
                await self._bus.aclose()
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # this task is being cancelled, not just the event consumer
            finally:
                if self._config_dir:
                    shutil.rmtree(self._config_dir, ignore_errors=True)
