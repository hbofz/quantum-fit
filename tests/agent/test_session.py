import asyncio
import re
import shutil

import anyio
import pytest
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, CLIConnectionError, ResultError, SystemMessage,
                              TextBlock, ToolResultBlock, ToolUseBlock, UserMessage)
from conftest import FAKE_KEY, INIT, StubClient, clean_env, result

from qfit.agent import config, session
from qfit.agent.events import to_json


class Minimal(session.AgentSession):
    """The base session with the least options a client needs, so its own behaviour can be tested alone."""

    async def _connect_options(self) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(model="claude-opus-5-5", cwd=self.workdir,
                                  env=session.isolated_env(session.load_keys(), self._new_config_dir()))


@pytest.fixture
def files():  # the files a session starts with, as a sample's data would be
    return {"fields.xlsx": b"sites", "towns.csv": b"id,name\n"}


def make_session(files, tmp_path, monkeypatch, turns, **kw):
    clean_env(monkeypatch)
    monkeypatch.setattr(session, "load_keys", lambda: {"ANTHROPIC_API_KEY": FAKE_KEY})
    events, clients = [], []

    def factory(options):
        clients.append(StubClient(options, turns))
        return clients[0]

    inputs = tmp_path / "work" / "in"
    inputs.mkdir(parents=True)
    for name, data in files.items():
        (inputs / name).write_bytes(data)
    s = Minimal(tmp_path / "work", inputs, events.append, None, client_factory=factory, **kw)
    return s, events, clients


def test_load_keys(tmp_path, monkeypatch):
    env = tmp_path / "env"
    env.write_text("# keys\nANTHROPIC_API_KEY=superseded\nANTHROPIC_API_KEY=\"from-file\"\nOPENAI_API_KEY='openai-file'\n\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-env")
    assert config.load_keys(env) == {"ANTHROPIC_API_KEY": "from-file"}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    assert config.load_keys(env)["ANTHROPIC_API_KEY"] == "from-env"
    assert config.load_keys(tmp_path / "missing") == {"ANTHROPIC_API_KEY": "from-env"}


def test_missing_key_message(tmp_path, monkeypatch):
    env = tmp_path / "env"
    env.write_text("OPENAI_API_KEY=sk-openai-secret\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError) as e:
        config.load_keys(env)
    assert str(env) in str(e.value) and "ANTHROPIC_API_KEY" in str(e.value)
    assert "sk-openai-secret" not in str(e.value)


async def test_keys_never_in_events(files, tmp_path, monkeypatch):
    turn = [INIT, AssistantMessage([TextBlock("Hello")], "m"), result()]
    s, events, clients = make_session(files, tmp_path, monkeypatch, [turn, [ResultError("boom", {"subtype": "x"})]])
    await s.start()
    assert clients[0].options.env["ANTHROPIC_API_KEY"] == FAKE_KEY
    await s.send("Hi")
    await s.send("Again")
    await s.close()
    assert events and not any(FAKE_KEY in to_json(e) for e in events)


async def test_send_translates_until_result(files, tmp_path, monkeypatch):
    tool = "mcp__qfit__load_client_data"
    turn = [INIT, AssistantMessage([TextBlock("Loading")], "m"), AssistantMessage([ToolUseBlock("t1", tool, {})], "m"),
            UserMessage([ToolResultBlock("t1", "{}")]), result(cost=0.05)]
    second = [SystemMessage("init", {"subtype": "init", "tools": []}), result(cost=0.08)]
    s, events, clients = make_session(files, tmp_path, monkeypatch, [turn, second])
    await s.start()
    assert clients[0].connected and s.config_dir.is_dir() and s.config_dir.stat().st_mode & 0o777 == 0o700
    attached = tmp_path / "depots.csv"
    attached.write_text("a,b\n")
    await s.send("Load the data", [attached])
    assert (s.inputs / "depots.csv").read_text() == "a,b\n"
    assert clients[0].queries[0] == ("Load the data\n\nThe session's files: depots.csv (attached with this message), "
                                     "fields.xlsx, towns.csv")
    assert s.init_data == INIT.data
    await s.send("And now?")
    assert clients[0].queries[2] == "And now?"  # the files are listed on the first turn and with attachments
    assert s.init_data == INIT.data  # the first init is kept
    assert s.cost_usd == pytest.approx(0.08)  # each result reports the session's running total
    assert s.ended is None
    await s.close()
    assert [e.type for e in events] == ["agent.text", "tool.started", "tool.finished", "session.cost",
                                        "session.finished", "session.cost", "session.finished"]


async def test_error_result_then_exception_single_error_event(files, tmp_path, monkeypatch):
    turn = [INIT, result("error_max_budget_usd", is_error=True),
            ResultError("Claude Code returned an error result", {"subtype": "error_max_budget_usd"})]
    s, events, clients = make_session(files, tmp_path, monkeypatch, [turn])
    await s.start()
    await s.send("Go")
    assert s.ended == "error_max_budget_usd"
    await s.send("Go on")
    await s.close()
    errors = [e for e in events if e.type == "session.error"]
    assert len(errors) == 2 and errors[0].data["subtype"] == "error_max_budget_usd"
    assert "start a new session" in errors[1].data["message"] and "error_max_budget_usd" in errors[1].data["message"]
    assert [q.partition("\n")[0] for q in clients[0].queries] == ["Go"]  # the error turn never reached "done"
    assert s.workdir.is_dir()


async def test_sdk_exception_ends_session(files, tmp_path, monkeypatch, capsys):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [[INIT, CLIConnectionError("died in /home/x")]])
    await s.start()
    await s.send("Go")
    await s.close()
    assert s.ended == "CLIConnectionError"
    [error] = [e for e in events if e.type == "session.error"]
    assert error.data["message"] == "The session failed with an unexpected CLIConnectionError."
    assert "died in /home/x" in capsys.readouterr().err


async def test_close_removes_config_dir(files, tmp_path, monkeypatch):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [])
    await s.start()
    config_dir = s.config_dir
    assert config_dir.is_dir()
    await s.close()
    assert not config_dir.exists() and clients[0].disconnected
    await s.close()  # closing twice is harmless


async def test_turns_run_one_at_a_time(files, tmp_path, monkeypatch):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [[INIT, result()], [result()]])
    with pytest.raises(RuntimeError, match="start"):
        await s.send("Too early")
    await s.start()
    await asyncio.gather(s.send("One"), s.send("Two"))
    await s.close()
    assert [q.partition("\n")[0] for q in clients[0].queries] == ["One", "done", "Two", "done"]


async def test_attachments_refused(files, tmp_path, monkeypatch):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [])
    await s.start()
    inp = s.inputs
    sample = next(inp.iterdir())
    clash = tmp_path / sample.name
    clash.write_text("x")
    good = tmp_path / "good.csv"
    good.write_text("x")
    for files, match in [([clash], "already in the session"), ([good, good], "already in the session"),
                         ([tmp_path / ".."], "not a plain file name"),
                         ([good, tmp_path / "secret_dir" / "missing.csv"], "^Could not read missing.csv.$")]:
        with pytest.raises(session.AttachError, match=match) as e:
            await s.send("Here", files)
        assert str(tmp_path) not in str(e.value)
    (inp / "dangling.csv").symlink_to(tmp_path / "elsewhere.csv")
    for bad in ["dangling.csv", "n" * 300 + ".csv", "nul\x00.csv"]:
        src = tmp_path / "src" / bad
        if "\x00" not in bad and len(bad) < 255:
            src.parent.mkdir(exist_ok=True)
            src.write_text("x")
        with pytest.raises(session.AttachError, match=f"^Could not read {re.escape(bad)}.$"):
            await s.send("Here", [good, src])
        assert not (inp / "good.csv").exists()
    assert (inp / "dangling.csv").is_symlink() and not (tmp_path / "elsewhere.csv").exists()  # left untouched
    assert not (inp / "good.csv").exists()  # nothing half attached
    assert clients[0].queries == [] and sample.read_bytes() != b"x"
    await s.close()


async def test_attaching_the_same_file_again(files, tmp_path, monkeypatch):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [[INIT, result()]])
    await s.start()
    inp = s.inputs
    sites = tmp_path / "fields.xlsx"
    sites.write_bytes(files["fields.xlsx"])
    (inp / "link.xlsx").symlink_to(inp / sites.name)
    (tmp_path / "x").mkdir()
    shutil.copy(sites, tmp_path / "x" / "link.xlsx")
    with pytest.raises(session.AttachError, match="already in the session"):  # same bytes, but behind a symlink
        await s.send("Here", [tmp_path / "x" / "link.xlsx"])
    await s.send("Here", [sites])
    await s.close()
    assert clients[0].queries[0].endswith("The session's files: fields.xlsx (attached with this message), "
                                          "link.xlsx, towns.csv")
    assert (inp / sites.name).read_bytes() == sites.read_bytes() and not (inp / sites.name).is_symlink()


async def test_close_during_a_turn_ends_the_session(files, tmp_path, monkeypatch, capsys):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [[INIT, anyio.ClosedResourceError()]])
    await s.start()
    await s.send("Go")
    await s.close()
    assert s.ended == "ClosedResourceError"
    assert [e.type for e in events] == ["session.error"]
    assert capsys.readouterr().err == "The running turn ended because the session closed.\n"  # no traceback


async def test_cancelled_turn_ends_the_session(files, tmp_path, monkeypatch):
    class Hangs(StubClient):
        async def receive_response(self):
            yield INIT
            await asyncio.Event().wait()

    s, events, clients = make_session(files, tmp_path, monkeypatch, [])
    s.client_factory = lambda options: clients.append(Hangs(options, [])) or clients[0]
    await s.start()
    turn = asyncio.create_task(s.send("Go"))
    await asyncio.sleep(0.05)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert s.ended == "cancelled"
    await s.send("Next")
    await s.close()
    assert [q.partition("\n")[0] for q in clients[0].queries] == ["Go"]
    assert "has ended (cancelled)" in [e for e in events if e.type == "session.error"][-1].data["message"]


async def test_inherited_claude_environment_refused(files, tmp_path, monkeypatch):
    s, events, clients = make_session(files, tmp_path, monkeypatch, [])
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")
    monkeypatch.setenv("NODE_OPTIONS", "--require /tmp/x.js")
    monkeypatch.setenv("CLAUDECODE", "1")  # dropped by the SDK itself
    with pytest.raises(RuntimeError) as e:
        await s.start()
    assert "ANTHROPIC_BASE_URL" in str(e.value) and "NODE_OPTIONS" in str(e.value)
    assert "CLAUDECODE" not in str(e.value) and "proxy.invalid" not in str(e.value) and "x.js" not in str(e.value)
    assert clients == []  # never connected
    config_dir = s.config_dir
    await s.close()
    assert not config_dir.exists()
