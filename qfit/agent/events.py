"""Agent session events: SDK messages translated into one ordered stream."""
import asyncio
import dataclasses
import json
import math
import re
import textwrap
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import (AssistantMessage, ResultMessage, StreamEvent, TextBlock, ToolResultBlock, ToolUseBlock,
                              UserMessage)

TYPES = ("agent.text", "agent.delegated", "agent.returned", "tool.started", "tool.finished", "session.cost",
         "session.finished", "session.error", "output", "fit", "quantum.job", "agent.delta")
ORCHESTRATOR = "orchestrator"
DELEGATION_TOOLS = ("Agent", "Task")
TOOL_PREFIX = "mcp__qfit__"
MAX_RESULT_TEXT = 2000
# Claude Code hands a subagent's report back inside a frame: the tools it used, a notice about the report's
# authority, then the report with every line indented.
_HANDBACK = re.compile(r"\s*(<tools-used-before-summary>.*?</tools-used-before-summary>\s*)?"
                       r"(\[Subagent hand-back\].*?The report follows:\n)?", re.S)


@dataclass
class AgentEvent:
    type: str
    at: float  # unix time, seconds
    agent: str  # "orchestrator" or a subagent name
    data: dict


# Claude Code stands in for an image in a tool result with the host path it saved the image to.
_IMAGE_SOURCE = re.compile(r"\[Image: source: [^\]\n]*\]")


def _result_text(content) -> str:
    if content is None:
        return ""
    if not isinstance(content, str):
        content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    return _IMAGE_SOURCE.sub("[Image]", content)


def _report(text: str) -> str:
    """A subagent's report without the hand-back frame, de-indented; text without a frame is returned as it is."""
    m = _HANDBACK.match(text)
    if not (m.group(1) or m.group(2)):
        return text
    return textwrap.dedent(text[m.end():]).strip()


class Translator:
    """Turns the SDK message stream into AgentEvents, remembering which tool use spawned which subagent."""

    def __init__(self, max_result_text: int = MAX_RESULT_TEXT):
        self.max_result_text = max_result_text  # characters of a tool result or subagent report kept in an event
        self.subagents: dict[str, str] = {}  # Agent tool_use_id -> subagent name
        self.tools: dict[str, str] = {}  # other tool_use_id -> tool name
        self.sent: dict[int, int] = {}  # characters of each text block of the orchestrator's current message so far

    def translate(self, message, stopped: bool = False) -> list[AgentEvent]:
        """stopped: the message is the result of a turn the person stopped, which ends the turn, not the session."""
        now = time.time()
        if isinstance(message, ResultMessage):
            cost = AgentEvent("session.cost", now, ORCHESTRATOR, {
                "total_cost_usd": message.total_cost_usd, "num_turns": message.num_turns,
                "duration_ms": message.duration_ms})
            if stopped:
                end = AgentEvent("session.finished", now, ORCHESTRATOR, {"stopped": True})
            elif message.is_error:
                end = AgentEvent("session.error", now, ORCHESTRATOR,
                                 {"subtype": message.subtype, "errors": message.errors or []})
            else:
                end = AgentEvent("session.finished", now, ORCHESTRATOR, {})
            return [cost, end]
        if isinstance(message, StreamEvent):
            return self._stream(message, now)
        if not isinstance(message, (AssistantMessage, UserMessage)) or isinstance(message.content, str):
            return []  # system messages and the client's own prompt
        agent = self.subagents.get(message.parent_tool_use_id, ORCHESTRATOR)
        out = []
        for b in message.content:
            if isinstance(b, TextBlock) and isinstance(message, AssistantMessage):
                # an API error (rate_limit, billing_error, ...) arrives as assistant text; flag it so it is not shown as speech
                error = {"error": message.error} if message.error else {}
                out.append(AgentEvent("agent.text", now, agent, {"text": b.text, **error}))
            elif isinstance(b, ToolUseBlock) and b.name in DELEGATION_TOOLS:
                name = b.input.get("subagent_type") or "general-purpose"
                self.subagents[b.id] = name
                out.append(AgentEvent("agent.delegated", now, agent, {
                    "subagent_type": name, "description": b.input.get("description", "")}))
            elif isinstance(b, ToolUseBlock):
                name = b.name.removeprefix(TOOL_PREFIX)
                self.tools[b.id] = name
                out.append(AgentEvent("tool.started", now, agent, {"name": name, "input": b.input}))
            elif isinstance(b, ToolResultBlock) and b.tool_use_id in self.subagents:
                out.append(AgentEvent("agent.returned", now, agent, {
                    "subagent_type": self.subagents[b.tool_use_id], "is_error": bool(b.is_error),
                    "text": _report(_result_text(b.content))[:self.max_result_text]}))
            elif isinstance(b, ToolResultBlock):
                out.append(AgentEvent("tool.finished", now, agent, {
                    "name": self.tools.get(b.tool_use_id, ""), "is_error": bool(b.is_error),
                    "text": _result_text(b.content)[:self.max_result_text]}))
        return out

    def _stream(self, message: StreamEvent, now: float) -> list[AgentEvent]:
        """The orchestrator's text as it is written; a subagent's text, tool input and thinking arrive whole."""
        event = message.event
        if message.parent_tool_use_id is not None:
            return []
        if event.get("type") == "message_start":
            self.sent = {}
        delta = event.get("delta") or {}
        if event.get("type") != "content_block_delta" or delta.get("type") != "text_delta":
            return []
        i, text = event.get("index", 0), delta.get("text", "")
        offset = self.sent.get(i, 0)
        self.sent[i] = offset + len(text)
        return [AgentEvent("agent.delta", now, ORCHESTRATOR, {"text": text, "index": i, "offset": offset})]


def _plain(o):
    """Plain JSON values: sets become sorted lists, infinities and NaN become null."""
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: _plain(getattr(o, f.name)) for f in dataclasses.fields(o)}
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (set, frozenset)):
        return sorted(_plain(v) for v in o)
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o


def to_json(e: AgentEvent) -> str:
    return json.dumps(_plain(e))


_STOP = object()


class EventBus:
    """Delivers events emitted from any thread, in arrival order, to one handler running on the event loop."""

    def __init__(self, on_event: Callable[[AgentEvent], None]):
        self.on_event = on_event
        self._loop = self._queue = self._task = None
        self._closed = False

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._task = self._loop.create_task(self._consume())

    async def _consume(self):
        while (e := await self._queue.get()) is not _STOP:
            try:
                self.on_event(e)
            except Exception:
                traceback.print_exc()

    def emit(self, e: AgentEvent) -> None:
        if self._closed:
            return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, e)
        except RuntimeError:  # the loop is closed
            pass

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        # call_soon queues the stop marker behind any emits already scheduled from other threads
        self._loop.call_soon(self._queue.put_nowait, _STOP)
        await self._task
