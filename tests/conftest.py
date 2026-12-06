import asyncio
import json
import os
from pathlib import Path

import networkx as nx
import pytest
from claude_agent_sdk import ResultMessage, StreamEvent, SystemMessage

from qfit.agent import orchestrator, session
from qfit.model import Instance, Site


def all_zero_counts(serialized):
    return {"0" * len(json.loads(serialized)["register"]): 500}


# Stands in for qfit/quantum/emu_runner.py. The request's shots pick a behaviour: 101 prints log lines before the
# reply, 102 fails, 103 exits cleanly without a reply, 104 kills itself, 105 sleeps.
FAKE_RUNNER = """
import json, os, signal, sys, time
from pathlib import Path

request = json.loads(sys.stdin.read())
here = Path(__file__).parent
threads = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")
(here / "seen.json").write_text(json.dumps({"request": request, "nice": os.nice(0),
                                            "env": {k: os.environ.get(k) for k in threads}}))
(here / "pid").write_text(str(os.getpid()))
shots = request["shots"]
if shots == 101:
    print("loading the sequence")
    print("simulating")
elif shots == 102:
    print("boom", file=sys.stderr)
    sys.exit(1)
elif shots == 103:
    print("done, but no reply")
    sys.exit(0)
elif shots == 104:
    os.kill(os.getpid(), signal.SIGKILL)
elif shots == 105:
    time.sleep(60)
atoms = len(json.loads(request["sequence"])["register"])
print(json.dumps({"counts": {"0" * atoms: shots}, "emulator": "emu-fake 1.0", "settings": {}, "seconds": 0.1,
                  "nice": os.nice(0)}))
"""


def fake_runner(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    runner = folder / "fake_runner.py"
    runner.write_text(FAKE_RUNNER)
    return runner


def path_instance(weights):
    ids = [str(i) for i in range(len(weights))]
    return Instance([Site(i, i, 0.0, 0.0) for i in ids], dict(zip(ids, weights)), nx.path_graph(ids))


def _two_atom_sequence():
    from pulser import InterpolatedWaveform, Pulse, Register, Sequence
    from qfit.quantum.register import DELTA, DEVICE, DURATION_NS, OMEGA

    seq = Sequence(Register.from_coordinates([(0, 0), (5, 0)], center=False, labels=["a", "b"]), DEVICE)
    seq.declare_channel("rydberg_global", "rydberg_global")
    seq.add(Pulse(InterpolatedWaveform(DURATION_NS, OMEGA), InterpolatedWaveform(DURATION_NS, DELTA), 0), "rydberg_global")
    return seq


SEQ = _two_atom_sequence()


class _FakeJob:
    def __init__(self, result, status="DONE", errors=()):
        self.result, self.status, self.errors = result, status, list(errors)


class _FakeBatch:
    """Moves PENDING -> RUNNING -> final status on successive refresh() calls."""

    def __init__(self, id, counts, final, never_finishes, job_error=None):
        self.id, self.status, self._final, self._never = id, "PENDING", final, never_finishes
        self.created_at, self.start_datetime, self.end_datetime = "2026-11-12T10:00:00Z", None, None
        if job_error:  # the batch finishes but its job failed
            self.ordered_jobs = [_FakeJob(None, "ERROR", [job_error])]
        else:
            self.ordered_jobs = [_FakeJob(counts if final == "DONE" else None)]

    def refresh(self):
        if self.status == "PENDING":
            self.status, self.start_datetime = "RUNNING", "2026-11-12T10:00:05Z"
        elif self.status == "RUNNING" and not self._never:
            self.status, self.end_datetime = self._final, "2026-11-12T10:00:07Z"


class FakeClient:
    def __init__(self, counts=None, counts_for=None, never_finishes=False, fails=False, canceled=False, job_error=None):
        self.counts, self.counts_for, self.never_finishes, self.job_error = counts, counts_for, never_finishes, job_error
        self.final = "ERROR" if fails else "CANCELED" if canceled else "DONE"
        self.batches, self.created, self.cancelled = {}, [], False

    def create_batch(self, serialized, jobs, device_type, wait, tags):
        counts = self.counts_for(serialized) if self.counts_for else self.counts
        batch = _FakeBatch(f"b{len(self.batches)}", counts, self.final, self.never_finishes, self.job_error)
        self.batches[batch.id] = batch
        self.created.append({"serialized": serialized, "jobs": jobs, "device_type": device_type, "wait": wait, "tags": tags})
        return batch

    def get_batch(self, id):
        return self.batches[id]

    def cancel_batch(self, id):
        self.cancelled = True
        self.batches[id].status = "CANCELED"
        return self.batches[id]


FAKE_KEY = "sk-ant-test-0123456789abcdef"
INIT = SystemMessage("init", {"subtype": "init", "tools": orchestrator.TOOL_NAMES + ["Agent"]})


def result(subtype="success", is_error=False, cost=0.05):
    return ResultMessage(subtype=subtype, duration_ms=1200, duration_api_ms=900, is_error=is_error, num_turns=2,
                         session_id="s1", total_cost_usd=cost)


def interrupted(reason="aborted_streaming", is_error=True, cost=0.07):
    """The result the bundled Claude Code sends after interrupt(): the loop ends with terminal reason
    aborted_streaming (cut while the model was writing) or aborted_tools (cut while a tool ran), after a user row
    "[Request interrupted by user]" (or "... for tool use"). Both reasons count as aborts, so the result is
    error_during_execution with is_error set, unless the transcript already ends cleanly, when it is success.
    total_cost_usd is the session's running total."""
    return ResultMessage(subtype="error_during_execution" if is_error else "success", duration_ms=900,
                         duration_api_ms=700, is_error=is_error, num_turns=3, session_id="s1", total_cost_usd=cost,
                         errors=["Request interrupted by user"] if is_error else None, terminal_reason=reason)


def delta(text, index=0, parent=None, kind="text_delta"):
    key = "text" if kind == "text_delta" else "partial_json" if kind == "input_json_delta" else "thinking"
    return StreamEvent("u1", "s1", {"type": "content_block_delta", "index": index,
                                    "delta": {"type": kind, key: text}}, parent)


WAIT_FOR_INTERRUPT = object()  # a turn item at which the turn waits until interrupt() is called


class StubClient:
    """Records queries and plays one scripted turn per receive_response call; an exception in a turn is raised."""

    def __init__(self, options, turns):
        self.options, self.turns = options, list(turns)
        self.queries, self.connected, self.disconnected = [], False, False
        self.interrupts, self.waiting = 0, False
        self._interrupted = asyncio.Event()

    async def connect(self):
        self.connected = True

    async def query(self, prompt):
        self.queries.append(prompt)

    async def interrupt(self):
        self.interrupts += 1
        self._interrupted.set()

    async def receive_response(self):
        for m in self.turns.pop(0):
            await asyncio.sleep(0)
            if m is WAIT_FOR_INTERRUPT:
                self.waiting = True
                try:
                    await self._interrupted.wait()
                finally:
                    self.waiting = False
                self._interrupted.clear()
                continue
            if isinstance(m, Exception):
                raise m
            yield m
        self.queries.append("done")

    async def disconnect(self):
        self.disconnected = True


def clean_env(monkeypatch):
    """AgentSession.start refuses inherited ANTHROPIC_*, CLAUDE* and NODE_OPTIONS."""
    for k in list(os.environ):
        if k.startswith(("ANTHROPIC_", "CLAUDE")) or k == "NODE_OPTIONS":
            monkeypatch.delenv(k)


@pytest.fixture
def fake_keys(monkeypatch):
    monkeypatch.setattr(session, "load_keys", lambda: {"ANTHROPIC_API_KEY": FAKE_KEY})
