import asyncio
import json
import shutil
import time
from pathlib import Path

import pytest
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, CLIConnectionError, StreamEvent, TextBlock,
                              ToolUseBlock)
from conftest import INIT, WAIT_FOR_INTERRUPT, StubClient, clean_env, interrupted, result

from qfit.agent import session
from qfit.agent.config import MAX_OUTPUT_TOKENS, PRICES_PER_MTOK
from qfit.web import contract, sessions
from qfit.web.guard import DEMO
from qfit.web.sessions import (CONTINUE_HINT, Busy, Conflict, Ended, EventLog, FinishedSession, LiveSession,
                               Registry, Unavailable)

ID = "abcdefghijkl"
# A model with a price row and one without, each with its session budget.
PROFILES = {"priced": ("claude-opus-5-5", 4.00), "unpriced": ("claude-sonnet-5-5", 1.50)}


@pytest.fixture(autouse=True)
def env(monkeypatch, fake_keys):
    clean_env(monkeypatch)
    monkeypatch.setattr(sessions, "END_WAIT_S", 0.1)  # the stub clients that hang ignore the interrupt


class Agent(session.AgentSession):
    """The base agent session with the least options a client needs."""

    async def _connect_options(self) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(model=self.model_name, max_budget_usd=self.max_budget_usd, cwd=self.workdir,
                                  env=session.isolated_env(session.load_keys(), self._new_config_dir()))


class Live(LiveSession):
    """LiveSession driving the base agent session, so the web session's own behaviour is tested alone."""

    @classmethod
    async def start(cls, id, root, on_cost, profile="unpriced", budget_usd=None, client_factory=StubClient):
        model, budget = PROFILES[profile]
        self = cls(id, root, profile, budget_usd or budget, on_cost)
        self.inputs.mkdir(parents=True, exist_ok=True)
        self._eng = Agent(self.workdir, self.inputs, self._on_event, self.budget_usd, client_factory)
        self._eng.model_name = model
        await self._launch()
        return self


async def until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


async def start_live(tmp_path, turns, client=StubClient, profile="unpriced", **kw):
    costs, clients = [], []

    def factory(options):
        clients.append(client(options, turns))
        return clients[-1]

    s = await Live.start(ID, tmp_path / "runs", lambda id, delta: costs.append((id, delta)), profile,
                         client_factory=factory, **kw)
    return s, costs, clients


def types(log):
    return [e["type"] for e in log.events]


def finished(s):
    return not s.busy and s.log.events[-1]["type"] in ("session.finished", "session.error")


def write_recording(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


def ev(type, at, data=None, agent="orchestrator"):
    return {"type": type, "at": at, "agent": agent, "data": data or {}}


def test_event_log_appends_and_persists(tmp_path):
    log = EventLog(tmp_path / "events.jsonl")
    assert [log.append(ev("agent.text", 1000.0 + i, {"text": f"t{i}"})) for i in range(3)] == [0, 1, 2]
    loaded = EventLog.load(tmp_path / "events.jsonl")
    assert loaded.events == log.events and loaded.closed


async def test_follow_from_offset_then_live():
    log = EventLog(None)
    for i in range(3):
        log.append({"n": i})
    got = []

    async def read():
        async for i, e in log.follow(2):
            got.append((i, e["n"]))

    reader = asyncio.create_task(read())
    await asyncio.sleep(0)
    log.append({"n": 3})
    await asyncio.sleep(0)
    log.append({"n": 4})
    log.close()
    await asyncio.wait_for(reader, 1)
    assert got == [(2, 2), (3, 3), (4, 4)] and log.closed


async def test_two_followers_same_order():
    log = EventLog(None)

    async def read():
        return [e["n"] async for _, e in log.follow(0)]

    readers = [asyncio.create_task(read()) for _ in range(2)]
    await asyncio.sleep(0)
    for i in range(5):
        log.append({"n": i})
        if i % 2:
            await asyncio.sleep(0)
    log.close()
    assert await asyncio.wait_for(asyncio.gather(*readers), 1) == [list(range(5))] * 2


async def test_live_session_with_stub_client(tmp_path):
    tool = "mcp__qfit__load_client_data"
    turn = [INIT, AssistantMessage([TextBlock("Loading")], "m"), AssistantMessage([ToolUseBlock("t1", tool, {})], "m"),
            result(cost=0.12)]
    s, costs, clients = await start_live(tmp_path, [turn])
    attached = tmp_path / "upload" / "depots.csv"
    attached.parent.mkdir()
    attached.write_text("a,b\n")
    await s.send("Load the data", [attached])
    await until(lambda: finished(s))
    assert types(s.log)[:2] == ["session.started", "user.message"]
    assert s.log.events[0]["agent"] == "web" and s.log.events[0]["data"] == {
        "mode": "live", "profile": "unpriced", "budget_usd": 1.50}
    assert s.log.events[1]["agent"] == "user"
    assert s.log.events[1]["data"] == {"text": "Load the data", "files": ["depots.csv"]}
    assert clients[0].queries[0].startswith("Load the data\n\nThe session's files: depots.csv")
    assert types(s.log)[-2:] == ["session.cost", "session.finished"]
    assert costs == [(ID, pytest.approx(0.12))] and s.cost_usd == pytest.approx(0.12)
    await s.close("closed by viewer")
    assert contract.check(s.log.events) == []
    assert EventLog.load(tmp_path / "runs" / ID / "events.jsonl").events == s.log.events


async def test_sdk_calls_share_one_task(tmp_path):
    tasks = []

    class Recording(StubClient):
        async def connect(self):
            tasks.append(asyncio.current_task())
            await super().connect()

        async def query(self, prompt):
            tasks.append(asyncio.current_task())
            await super().query(prompt)

        async def disconnect(self):
            tasks.append(asyncio.current_task())
            await super().disconnect()

    s, _, _ = await start_live(tmp_path, [[INIT, result(cost=0.05)], [result(cost=0.08)]], client=Recording)
    for text in ("One", "Two"):
        await s.send(text, [])
        await until(lambda: not s.busy)
    await s.close("closed by viewer")
    assert len(tasks) == 4 and len(set(tasks)) == 1 and tasks[0] is not asyncio.current_task()


async def test_cost_deltas_sum_to_session_total(tmp_path):
    s, costs, _ = await start_live(tmp_path, [[INIT, result(cost=0.12)], [result(cost=0.30)]])
    for text in ("One", "Two"):
        await s.send(text, [])
        await until(lambda: finished(s))
    await s.close("closed by viewer")
    assert [d for _, d in costs] == [pytest.approx(0.12), pytest.approx(0.18)]
    assert s.cost_usd == pytest.approx(0.30)


async def test_live_send_over_budget_raises_ended(tmp_path):
    s, _, clients = await start_live(tmp_path, [[INIT, result(cost=0.12)], [result()]], budget_usd=0.10)
    assert s.log.events[0]["data"]["budget_usd"] == 0.10 and clients[0].options.max_budget_usd == 0.10
    await s.send("One", [])
    await until(lambda: finished(s))
    with pytest.raises(Ended) as e:
        await s.send("Two", [])
    assert str(e.value) == f"This session reached its spending limit of $0.10. {CONTINUE_HINT}"
    await s.close("closed by viewer")
    assert [q for q in clients[0].queries if q != "done"] == [clients[0].queries[0]]


async def test_live_send_while_busy_raises(tmp_path):
    s, _, clients = await start_live(tmp_path, [[INIT, result()]])
    await s.send("One", [])
    with pytest.raises(Busy, match="^The agent is still working on your last message.$"):
        await s.send("Two", [])
    await until(lambda: not s.busy)
    await s.close("closed by viewer")
    assert types(s.log).count("user.message") == 1


async def test_live_send_after_end_raises(tmp_path):
    s, _, _ = await start_live(tmp_path, [[INIT, result("error_max_turns", is_error=True)]])
    await s.send("One", [])
    await until(lambda: finished(s))
    assert s.ended == "error_max_turns"
    with pytest.raises(Ended) as e:
        await s.send("Two", [])
    assert str(e.value) == f"This session has ended (error_max_turns). {CONTINUE_HINT}"
    await s.close("closed by viewer")
    with pytest.raises(Ended):
        await s.send("Three", [])


async def test_send_refuses_name_taken_by_another_file(tmp_path):
    s, _, clients = await start_live(tmp_path, [[INIT, result()]])
    (s.inputs / "lanes.xlsx").write_bytes(b"lanes")
    clash = tmp_path / "upload" / "lanes.xlsx"
    clash.parent.mkdir()
    clash.write_bytes(b"other bytes")
    with pytest.raises(Conflict) as e:
        await s.send("Here", [clash])
    assert str(e.value) == "A file named lanes.xlsx is already in the session; rename it and attach it again."
    assert not s.busy and "user.message" not in types(s.log) and clients[0].queries == []
    shutil.copy(s.inputs / "lanes.xlsx", clash)
    await s.send("Here", [clash])
    await until(lambda: finished(s))
    assert s.log.events[1]["data"]["files"] == ["lanes.xlsx"] and s.ended is None
    await s.close("closed by viewer")


async def test_owner_reports_unexpected_failure(tmp_path, capsys):
    class Breaks(StubClient):
        async def query(self, prompt):
            raise KeyError("detail from /home/someone")

    s, _, _ = await start_live(tmp_path, [], client=Breaks)
    await s.send("Go", [])
    await until(lambda: finished(s))
    assert s.log.events[-1]["type"] == "session.error"
    assert s.log.events[-1]["data"] == {"message": "The turn failed with an unexpected KeyError."}
    assert s.ended == "error"
    with pytest.raises(Ended, match=r"has ended \(error\)"):
        await s.send("Again", [])
    await s.close("closed by viewer")
    assert "detail from /home/someone" in capsys.readouterr().err  # the server log only


async def test_start_failure_is_unavailable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")
    with pytest.raises(Unavailable) as e:
        await start_live(tmp_path, [])
    assert str(e.value) == "A new session cannot start on this server right now. Try again in a few minutes."
    assert "ANTHROPIC" not in str(e.value)
    assert "ANTHROPIC_BASE_URL" in capsys.readouterr().err


async def test_start_failure_leaves_nothing_behind(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")

    async def broken(self):
        raise RuntimeError("close failed")

    monkeypatch.setattr(Agent, "close", broken)
    with pytest.raises(Unavailable):
        await start_live(tmp_path, [])
    assert not (tmp_path / "runs" / ID).exists() and Registry(tmp_path / "runs").get(ID, DEMO) is None


async def test_start_failure_never_connects(tmp_path, monkeypatch):
    monkeypatch.setenv("NODE_OPTIONS", "--require x.js")
    clients = []
    with pytest.raises(Unavailable):
        await Live.start(ID, tmp_path / "runs", lambda *a: None, client_factory=lambda options: clients.append(options))
    assert clients == []


async def test_close_during_turn_ends_cancelled(tmp_path):
    class Hangs(StubClient):
        async def receive_response(self):
            yield INIT
            await asyncio.Event().wait()

        async def disconnect(self):
            self.cancelling = asyncio.current_task().cancelling()  # nothing left over to cancel the clean-up
            await super().disconnect()

    s, _, clients = await start_live(tmp_path, [], client=Hangs)
    await s.send("Go", [])
    await until(lambda: clients[0].queries)
    done, _ = await asyncio.wait({asyncio.create_task(s.close("closed by viewer"))}, timeout=2)  # never cancels it
    assert done, "close did not end the running turn"
    assert s.ended == "cancelled" and clients[0].disconnected and clients[0].cancelling == 0
    assert s.log.events[-1] == {**s.log.events[-1], "type": "session.closed", "data": {"reason": "closed by viewer"}}
    assert s.log.closed
    with pytest.raises(Ended, match=r"has ended \(cancelled\)"):
        await s.send("Next", [])
    await s.close("closed again")  # harmless
    assert types(s.log).count("session.closed") == 1


class HangsAfter(StubClient):
    """Plays its one scripted turn, then hangs without ever answering the interrupt."""

    async def receive_response(self):
        for m in self.turns.pop(0):
            await asyncio.sleep(0)
            yield m
        await asyncio.Event().wait()


OPUS = PRICES_PER_MTOK["claude-opus-5-5"]


def opus(id, input=0, output=0, parent=None, model="claude-opus-5-5"):
    return AssistantMessage([TextBlock("Working")], model, parent_tool_use_id=parent, message_id=id,
                            usage={"input_tokens": input, "output_tokens": output, "cache_creation_input_tokens": 0,
                                   "cache_read_input_tokens": 0})


def priced(input=0, output=0):
    return (input * OPUS["input"] + output * OPUS["output"]) / 1e6


def in_flight(largest):
    return ((largest + 100_000) * OPUS["cache_write"] + MAX_OUTPUT_TOKENS * OPUS["output"]) / 1e6


def booked(costs):
    return sum(d for _, d in costs)


PRICED_BUDGET = PROFILES["priced"][1]


async def end_hanging_turn(tmp_path, turn, client=None, profile="priced", **kw):
    s, costs, clients = await start_live(tmp_path, [turn], client=client or HangsAfter, profile=profile, **kw)
    await s.send("Go", [])
    await until(lambda: clients[0].queries)
    await asyncio.sleep(0.05)  # the scripted messages have all been read
    await s.close("closed by viewer")
    return s, costs, clients


async def test_closed_turn_books_the_estimate(tmp_path):
    s, costs, clients = await end_hanging_turn(tmp_path, [INIT])
    estimate = min(PRICED_BUDGET, in_flight(0) + sessions.VERIFIER_ALLOWANCE_USD)
    assert costs == [(ID, pytest.approx(estimate))] and s.cost_usd == pytest.approx(estimate)
    assert clients[0].interrupts == 1 and s.ended == "cancelled"


async def test_end_books_the_reported_spend(tmp_path):
    s, costs, clients = await start_live(tmp_path, [[INIT, WAIT_FOR_INTERRUPT, interrupted(cost=0.40)]])
    await s.send("Go", [])
    await until(lambda: clients[0].waiting)
    await s.close("closed by viewer")
    assert costs == [(ID, pytest.approx(0.40))] and clients[0].interrupts == 1
    assert types(s.log).count("session.closed") == 1 and s.log.events[-1]["data"] == {"reason": "closed by viewer"}
    assert "session.finished" in types(s.log) and not any("stopped" in e["data"] for e in s.log.events)


@pytest.mark.parametrize("budget", [None, 20.0])
async def test_end_without_a_result_books_an_estimate(tmp_path, budget):
    turn = [INIT, opus("m1", 50_000, 5_000), opus("m1", 50_000, 3_000), opus("m2", 10_000, parent="t1")]
    s, costs, _ = await end_hanging_turn(tmp_path, turn, budget_usd=budget)
    spend = priced(50_000, 5_000) + priced(10_000)
    assert s._eng.turn_spend_usd == pytest.approx(spend)
    total = 1.5 * spend + in_flight(55_000) + 1.00
    assert booked(costs) == pytest.approx(min(budget or PRICED_BUDGET, total))
    if budget:
        assert total < budget  # the uncapped sum


async def test_in_flight_call_is_allowed_for(tmp_path):
    start = StreamEvent("u1", "s1", {"type": "message_start", "message": {
        "id": "m3", "model": "claude-opus-5-5", "usage": {"input_tokens": 80_000, "output_tokens": 1}}})
    more = StreamEvent("u2", "s1", {"type": "message_delta", "usage": {"output_tokens": 2_000}})
    s, costs, clients = await start_live(tmp_path, [[INIT, start, more]], client=HangsAfter, budget_usd=20.0,
                                         profile="priced")
    assert s._eng.in_flight_usd == pytest.approx(in_flight(0))
    await s.send("Go", [])
    await until(lambda: s._eng.largest_call_input)
    await asyncio.sleep(0.05)
    assert s._eng.turn_spend_usd == pytest.approx(priced(80_000, 2_000))
    assert s._eng.largest_call_input == 82_000 and s._eng.in_flight_usd == pytest.approx(in_flight(82_000))
    await s.close("closed by viewer")
    assert booked(costs) == pytest.approx(1.5 * priced(80_000, 2_000) + in_flight(82_000) + 1.00)


@pytest.mark.parametrize("budget", [None, 20.0])
async def test_unpriced_model_books_the_rest(tmp_path, budget):
    s, costs, _ = await end_hanging_turn(tmp_path, [INIT, opus("m1", 1_000, model="claude-unknown")],
                                         budget_usd=budget)
    assert s._eng.turn_spend_usd is None and booked(costs) == pytest.approx(budget or PRICED_BUDGET)


@pytest.mark.parametrize("budget", [None, 20.0])
async def test_session_model_without_a_price_books_the_rest(tmp_path, budget):
    # a model with no price row, so the in-flight call cannot be bounded
    s, costs, _ = await end_hanging_turn(tmp_path, [INIT, opus("m1", 1_000)], profile="unpriced", budget_usd=budget)
    assert s._eng.model == PROFILES["unpriced"][0] and s._eng.model not in PRICES_PER_MTOK
    assert s._eng.turn_spend_usd == pytest.approx(priced(1_000)) and s._eng.in_flight_usd is None
    assert booked(costs) == pytest.approx(budget or PROFILES["unpriced"][1])


async def test_end_edges(tmp_path):
    s, costs, clients = await start_live(tmp_path, [])
    await s.close("closed by viewer")  # idle
    assert costs == [] and clients[0].interrupts == 0

    s, costs, clients = await end_hanging_turn(tmp_path / "twice", [INIT], budget_usd=20.0)
    await s.close("closed again")
    assert len(costs) == 1 and clients[0].interrupts == 1

    s, costs, clients = await start_live(tmp_path / "finishes", [[INIT, WAIT_FOR_INTERRUPT, result(cost=0.20)]])
    await s.send("Go", [])
    await until(lambda: clients[0].waiting)
    await s.close("closed by viewer")
    assert costs == [(ID, pytest.approx(0.20))]

    turn = [INIT, WAIT_FOR_INTERRUPT, interrupted(cost=None)]
    s, costs, clients = await start_live(tmp_path / "uncosted", [turn], budget_usd=20.0, profile="priced")
    await s.send("Go", [])
    await until(lambda: clients[0].waiting)
    await s.close("closed by viewer")  # stopped by End's own interrupt, but with no total
    assert booked(costs) == pytest.approx(in_flight(0) + 1.00)

    class IgnoresInterrupt(HangsAfter):
        async def interrupt(self):
            await asyncio.Event().wait()

    s, costs, _ = await asyncio.wait_for(end_hanging_turn(tmp_path / "hung", [INIT], client=IgnoresInterrupt,
                                                          budget_usd=20.0), 2)
    assert booked(costs) == pytest.approx(in_flight(0) + 1.00) and s.log.closed


async def test_failed_turn_books_rest_of_budget(tmp_path, capsys):
    s, costs, _ = await start_live(tmp_path, [[INIT, result(cost=0.12)], [INIT, CLIConnectionError("died")]])
    for text in ("One", "Two"):
        await s.send(text, [])
        await until(lambda: finished(s))
    await s.close("closed by viewer")
    assert [d for _, d in costs] == [pytest.approx(0.12), pytest.approx(1.38)]
    assert s.cost_usd == pytest.approx(1.50)


async def test_refused_attachment_books_nothing(tmp_path):
    s, costs, clients = await start_live(tmp_path, [])
    await s.send("Here", [tmp_path / "missing.csv"])  # passes the name check, then cannot be read
    await until(lambda: finished(s))
    assert s.log.events[-1]["data"] == {"message": "Could not read missing.csv."}
    assert clients[0].queries == [] and costs == [] and s.ended == "error"
    await s.close("closed by viewer")


async def test_other_value_error_text_stays_in_the_log(tmp_path, capsys):
    class Breaks(StubClient):
        async def query(self, prompt):
            raise ValueError("bad value from /home/someone")

    s, _, _ = await start_live(tmp_path, [], client=Breaks)
    await s.send("Go", [])
    await until(lambda: finished(s))
    assert s.log.events[-1]["data"] == {"message": "The turn failed with an unexpected ValueError."}
    await s.close("closed by viewer")
    assert "bad value from /home/someone" in capsys.readouterr().err


async def test_send_refuses_repeated_name(tmp_path):
    s, _, _ = await start_live(tmp_path, [])
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "depots.csv").write_text(d)
    with pytest.raises(Conflict, match="^A file named depots.csv is already in the session"):
        await s.send("Here", [tmp_path / "a" / "depots.csv", tmp_path / "b" / "depots.csv"])
    assert not s.busy and "user.message" not in types(s.log)
    await s.close("closed by viewer")


async def test_failing_agent_close_still_closes_log(tmp_path, monkeypatch, capsys):
    s, _, _ = await start_live(tmp_path, [])

    async def broken(self):
        raise RuntimeError("close failed")

    monkeypatch.setattr(Agent, "close", broken)
    await s.close("closed by viewer")
    assert s.log.closed and s.log.events[-1]["data"] == {"reason": "closed by viewer"}
    assert "close failed" in capsys.readouterr().err


async def test_disk_quota_closes_session(tmp_path, monkeypatch):
    class Writes(StubClient):
        async def receive_response(self):
            (Path(self.options.cwd) / "out" / "big.bin").write_bytes(b"x" * 2000)
            async for m in super().receive_response():
                yield m

    s, _, _ = await start_live(tmp_path, [[INIT, result()]], client=Writes)
    (s.workdir / "out").mkdir()
    # the cap sits just above what is already there
    monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", s.disk_bytes() + 1000)
    await s.send("Go", [])
    await until(lambda: s.log.closed)
    assert s.log.events[-1]["type"] == "session.closed"
    assert s.log.events[-1]["data"] == {"reason": "file space used up"}
    assert s.ended == "file space used up"


async def test_disk_bytes_does_not_follow_symlinks(tmp_path):
    s, _, _ = await start_live(tmp_path, [])
    (s.workdir / "out").mkdir()
    before = s.disk_bytes()
    big = tmp_path / "elsewhere"
    big.mkdir()
    (big / "huge.bin").write_bytes(b"x" * 100_000)
    (s.workdir / "out" / "link").symlink_to(big)
    assert s.disk_bytes() < before + 1000
    await s.close("closed by viewer")


async def test_disk_bytes_counts_small_files_and_directories(tmp_path):
    s, _, _ = await start_live(tmp_path, [])
    before = s.disk_bytes()
    for i in range(50):
        (s.workdir / f"d{i}").mkdir()
        (s.workdir / f"d{i}" / "f").write_bytes(b"x")
    assert s.disk_bytes() - before >= 50 * 4096  # 50 bytes of content, but each file takes at least a block
    await s.close("closed by viewer")


def test_registry_rejects_bad_ids(tmp_path, monkeypatch):
    def touched(self, *a, **kw):
        raise AssertionError(f"looked at {self}")

    for name in ("exists", "is_file", "open", "read_text"):
        monkeypatch.setattr(Path, name, touched)
    registry = Registry(tmp_path)
    for bad in ["../x", "..%2Fx", "abcdefghijk", "abcdefghijklm", "abcdefghijk/", "abcdefghijkl\n", "", None]:
        assert registry.get(bad, DEMO) is None


async def test_close_closes_the_log(tmp_path):
    s, _, _ = await start_live(tmp_path, [])
    await s.close("closed by viewer")
    assert s.log.events[-1]["type"] == "session.closed" and s.log.closed
    assert EventLog.load(tmp_path / "runs" / ID / "events.jsonl").events[-1]["type"] == "session.closed"


def test_finished_session_appends_closed_when_missing(tmp_path):
    path = write_recording(tmp_path / "events.jsonl", [ev("session.started", 1000.0, agent="web"),
                                                       ev("agent.text", 1001.0)])
    before = path.read_text()
    s = FinishedSession(ID, EventLog.load(path))
    assert types(s.log) == ["session.started", "agent.text", "session.closed"]
    assert s.log.events[-1]["data"] == {"reason": "server restarted"} and s.log.closed
    assert path.read_text() == before
    assert (s.mode, s.busy) == ("finished", False)
    closed = FinishedSession(ID, EventLog.load(path))
    closed.log.events[-1:] = [ev("session.closed", 1002.0, {"reason": "idle"}, agent="web")]
    assert types(FinishedSession(ID, closed.log).log).count("session.closed") == 1


async def test_finished_session_refuses_messages(tmp_path):
    s = FinishedSession(ID, EventLog.load(write_recording(tmp_path / "e.jsonl", [ev("agent.text", 1.0)])))
    with pytest.raises(Ended, match=f"^This session has ended. {CONTINUE_HINT}$"):
        await s.send("Hi", [])
    await s.close("idle")


def test_registry_restores_finished_session_from_disk(tmp_path):
    (tmp_path / ID).mkdir()
    events = [ev("session.started", 1000.0, agent="web"), ev("session.closed", 1001.0, {"reason": "idle"}, "web")]
    write_recording(tmp_path / ID / "events.jsonl", events)
    s = Registry(tmp_path).get(ID, DEMO)
    assert isinstance(s, FinishedSession) and s.id == ID and s.log.events == events
    assert Registry(tmp_path).get("zyxwvutsrqpo", DEMO) is None


async def test_sweep_closes_idle_live_session(tmp_path):
    s, _, clients = await start_live(tmp_path, [])
    registry = Registry(tmp_path / "runs")
    registry.sessions[ID] = s
    s.last_activity = 1000.0
    await registry.sweep(1000.0 + sessions.IDLE_LIVE_S - 1)
    assert registry.get(ID, DEMO) is s and not s.log.closed
    await registry.sweep(1000.0 + sessions.IDLE_LIVE_S + 1)
    assert s.log.closed and s.log.events[-1]["data"] == {"reason": "idle"} and clients[0].disconnected
    assert ID not in registry.sessions
    assert isinstance(registry.get(ID, DEMO), FinishedSession)  # still readable from disk


async def test_attached_follower_keeps_session_alive(tmp_path):
    s, _, _ = await start_live(tmp_path, [])
    registry = Registry(tmp_path / "runs")
    registry.sessions[ID] = s
    s.last_activity = 1000.0
    follower = s.log.follow(0)
    await anext(follower)
    await registry.sweep(1000.0 + sessions.IDLE_LIVE_S + 1)
    assert not s.log.closed
    await follower.aclose()
    await registry.close_all()
    assert s.log.closed and registry.sessions == {}


async def test_ended_session_closes_after_grace(tmp_path):
    s, _, clients = await start_live(tmp_path, [[INIT, result("error_max_turns", is_error=True)]])
    registry = Registry(tmp_path / "runs")
    registry.sessions[ID] = s
    follower = s.log.follow(0)
    await anext(follower)
    await s.send("Go", [])
    await until(lambda: finished(s))
    await registry.sweep(1000.0)
    await registry.sweep(1000.0 + sessions.ENDED_GRACE_S - 1)
    assert not s.log.closed
    await registry.sweep(1000.0 + sessions.ENDED_GRACE_S)  # a viewer still attached does not keep it open
    assert s.log.closed and s.log.events[-1]["data"] == {"reason": "session ended"} and clients[0].disconnected
    await follower.aclose()


async def test_raising_ledger_never_takes_the_session_down(tmp_path, capsys):
    def ledger(id, delta):
        raise OSError("ledger disk full")

    s = await Live.start(ID, tmp_path / "runs", ledger,
                         client_factory=lambda o: StubClient(o, [[INIT, CLIConnectionError("died")]]))
    await s.send("Go", [])
    await until(lambda: finished(s))
    assert not s._task.done() and s.cost_usd == pytest.approx(1.50)  # booked even though the ledger failed
    registry = Registry(tmp_path / "runs")
    registry.sessions[ID] = s
    await registry.close_all()
    assert s.log.closed and registry.sessions == {} and "ledger disk full" in capsys.readouterr().err


async def test_cancelled_close_still_closes_once(tmp_path):
    class Hangs(StubClient):
        async def receive_response(self):
            yield INIT
            await asyncio.Event().wait()

    s, _, clients = await start_live(tmp_path, [], client=Hangs)
    await s.send("Go", [])
    await until(lambda: clients[0].queries)
    closers = [asyncio.create_task(s.close("a")), asyncio.create_task(s.close("b"))]
    await asyncio.sleep(0)
    closers[0].cancel()
    await asyncio.gather(*closers, return_exceptions=True)
    await until(lambda: s.log.closed)
    assert types(s.log).count("session.closed") == 1 and s.log.events[-1]["data"] == {"reason": "a"}
    assert clients[0].disconnected


async def test_result_with_unchanged_total_books_nothing_extra(tmp_path):
    s, costs, _ = await start_live(tmp_path, [[INIT, result("success", is_error=True, cost=0.0)]])
    await s.send("Go", [])
    await until(lambda: finished(s))
    assert costs == [] and s.cost_usd == 0.0 and s.ended  # an API error reported its (unchanged) total
    await s.close("closed by viewer")


async def test_owner_crash_closes_log_and_close_does_not_raise(tmp_path, capsys):
    s, _, _ = await start_live(tmp_path, [[INIT, result()]])

    def broken():
        raise PermissionError("walk failed")

    s.disk_bytes = broken
    await s.send("Go", [])
    await until(lambda: s.log.closed)
    assert s.log.events[-1]["data"] == {"reason": "error"} and not s.busy
    await s.close("closed by viewer")
    assert types(s.log).count("session.closed") == 1 and "walk failed" in capsys.readouterr().err


async def test_send_after_owner_crash_is_refused(tmp_path, capsys):
    s, _, clients = await start_live(tmp_path, [[INIT, result()], [INIT, result()]])

    def broken():
        raise PermissionError("walk failed")

    s.disk_bytes = broken
    await s.send("Go", [])
    await until(lambda: s.log.closed)
    with pytest.raises(Ended, match=r"has ended \(error\)"):
        await s.send("Again", [])
    assert types(s.log)[-1] == "session.closed" and len([q for q in clients[0].queries if q != "done"]) == 1
    await s.close("closed by viewer")  # retrieves and logs the owner's failure
    assert "walk failed" in capsys.readouterr().err


async def test_close_during_owner_crash_cleanup_closes_once(tmp_path, capsys):
    gate = asyncio.Event()

    class SlowDisconnect(StubClient):
        async def disconnect(self):
            await gate.wait()
            await super().disconnect()

    s, _, clients = await start_live(tmp_path, [[INIT, result()]], client=SlowDisconnect)

    def broken():
        raise PermissionError("walk failed")

    s.disk_bytes = broken
    await s.send("Go", [])
    await until(lambda: not s.busy)  # the owner crashed and is waiting on disconnect
    assert not s._task.done() and not s.log.closed
    closer = asyncio.create_task(s.close("closed by viewer"))
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.wait_for(closer, 2)
    assert s.log.closed and types(s.log).count("session.closed") == 1 and clients[0].disconnected
    assert not s._task.cancelled()  # the clean-up ran to the end


async def test_cancelled_agent_close_still_closes_log(tmp_path):
    class HangingDisconnect(StubClient):
        async def disconnect(self):
            await asyncio.Event().wait()

    s, _, _ = await start_live(tmp_path, [], client=HangingDisconnect)
    s._queue.put_nowait(sessions._CLOSE)  # the owner starts its clean-up and blocks on disconnect
    await asyncio.sleep(0.05)
    s._task.cancel()
    await asyncio.wait({s._task})
    assert s._task.cancelled() and s.log.closed and types(s.log).count("session.closed") == 1


async def test_cancelled_start_disconnects(tmp_path):
    connecting = asyncio.Event()

    class SlowConnect(StubClient):
        async def connect(self):
            connecting.set()
            await asyncio.Event().wait()

    clients = []

    def factory(options):
        clients.append(SlowConnect(options, []))
        return clients[-1]

    starting = asyncio.create_task(Live.start(ID, tmp_path / "runs", lambda *a: None, client_factory=factory))
    await asyncio.wait_for(connecting.wait(), 2)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert clients[0].disconnected and not (tmp_path / "runs" / ID).exists()


async def test_ephemeral_event_reaches_live_follower_only(tmp_path):
    log = EventLog(tmp_path / "events.jsonl")
    got = []

    async def follow():
        async for i, e in log.follow(0):
            got.append((i, e["type"]))
    task = asyncio.create_task(follow())
    await asyncio.sleep(0)  # a follower is registered once it runs
    log.append({"type": "a"}); log.publish({"type": "agent.delta"}); log.append({"type": "b"}); log.close()
    await task
    assert got == [(0, "a"), (None, "agent.delta"), (1, "b")]
    assert len(log.events) == 2 and len((tmp_path / "events.jsonl").read_text().splitlines()) == 2


async def test_follower_joining_mid_stream_gets_only_new_deltas(tmp_path):
    log = EventLog(None)
    log.append({"type": "a"}); log.publish({"type": "agent.delta", "data": {"text": "lost"}})  # nobody follows yet
    got = []

    async def follow():
        async for i, e in log.follow(0):
            got.append((i, e["type"]))
    task = asyncio.create_task(follow())
    await asyncio.sleep(0)  # the follower has taken a and waits
    log.append({"type": "b"}); log.publish({"type": "agent.delta"}); log.append({"type": "c"}); log.close()
    await task
    assert got == [(0, "a"), (1, "b"), (None, "agent.delta"), (2, "c")]  # in place within a burst, the early one gone


async def test_tail_delta_arrives_without_a_later_event():
    log = EventLog(None)
    got = []

    async def follow():
        async for i, e in log.follow(0):
            got.append((i, e["type"]))
    task = asyncio.create_task(follow())
    await asyncio.sleep(0)
    log.publish({"type": "agent.delta"})
    await asyncio.sleep(0.05)
    assert got == [(None, "agent.delta")]  # delivered while nothing else was logged
    log.append({"type": "a"}); log.close()
    await task


async def test_publish_on_a_closed_log_is_ignored():
    log = EventLog(None); log.close(); log.publish({"type": "agent.delta"})
    assert [x async for x in log.follow(0)] == []
