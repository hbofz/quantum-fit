import asyncio
import json
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ClaudeSDKError, TextBlock, UserMessage
from conftest import FAKE_KEY, INIT, WAIT_FOR_INTERRUPT, StubClient, clean_env, interrupted, result

from qfit.agent import container, orchestrator, quantum_runs, session
from qfit.agent.config import PROFILE
from qfit.agent.container import Workspace
from qfit.agent.events import TOOL_PREFIX, TYPES, Translator
from qfit.agent.outputs import ArtifactStore
from qfit.agent.quantum_runs import (EMU_MAX_ATOMS, EMU_SPARSE_MAX_ATOMS, EMU_SPARSE_MAX_DEGREE, EMU_SV_MAX_ATOMS,
                                     JobCap, QuantumConfig, QuantumRuns)
from qfit.agent.errors import ToolError
from qfit.quantum.emulator import CountsCache
from qfit.quantum.placement import EMU_MIN_UM

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "docs" / "reference" / "what-pasqal-can-solve.md"
DOCKER = shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
DISALLOWED = ["Bash", "Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "WebFetch", "WebSearch", "NotebookEdit",
              "TodoWrite", "Skill", "ToolSearch", "SendMessage", "Monitor", "TaskStop", "AskUserQuestion",
              "Agent(fork)"]
ENV_KEYS = {"ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
            "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
            "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"}
PROMPTS = REPO / "qfit" / "agent" / "prompts"


def quantum_config(tmp_path) -> QuantumConfig:
    log = tmp_path / "jobs.jsonl"
    return QuantumConfig(CountsCache(tmp_path / "counts.jsonl"), log, JobCap(log, 0), None)


def host_parts(tmp_path):
    ws = Workspace(tmp_path / "ws", "qfit-ws-unused", "test")
    store = ArtifactStore(tmp_path / "artifacts", "/api/sessions/s1/artifacts")
    return ws, store, QuantumRuns(ws, quantum_config(tmp_path), lambda e: None)


def make_session(tmp_path, monkeypatch, turns, stub=StubClient, **kw):
    clean_env(monkeypatch)
    monkeypatch.setattr(session, "load_keys", lambda: {"ANTHROPIC_API_KEY": FAKE_KEY})
    events, clients = [], []

    def factory(options):
        clients.append(stub(options, turns))
        return clients[0]

    s = orchestrator.WorkspaceSession(tmp_path / "s", events.append, REPO, quantum_config(tmp_path),
                                      "test" + uuid.uuid4().hex[:8], "test-" + uuid.uuid4().hex[:8],
                                      client_factory=factory, **kw)
    return s, events, clients


def without_docker(s, monkeypatch):
    monkeypatch.setattr(orchestrator, "image_ready", lambda: True)
    monkeypatch.setattr(s.workspace, "start", lambda: None)
    monkeypatch.setattr(s.workspace, "remove", lambda: None)


@pytest.fixture
def image():
    if not DOCKER:
        pytest.skip("Docker is not available")
    container.ensure_image()


def test_prompt_carries_decision_procedure_and_sentences_verbatim():
    prompt = orchestrator.orchestrator_prompt(REPO)
    reference = REFERENCE.read_text(encoding="utf-8")
    for start in ("When the problem fits natively:", "When the problem partly fits:",
                  "When the problem does not fit:"):
        paragraph = next(line for line in reference.splitlines() if line.startswith(start))
        assert paragraph in prompt
    assert reference[reference.index("## 6. Decision procedure"):].strip() in prompt
    assert "{decision_procedure}" not in prompt
    assert "change that part so it agrees with the result file's `statements`" in prompt
    assert "local detuning, which no current Pasqal machine offers" in prompt


def test_prompt_rules_from_the_live_runs():
    prompt = " ".join(orchestrator.orchestrator_prompt(REPO).split())
    # a weighted run is never native
    assert "is never native to today's machines" in prompt
    assert "only with local detuning, a per-atom control that today's hardware lacks" in prompt
    assert 'Record a weighted problem as "partly fits"' in prompt
    # the answer ends on what was and was not checked, and never shows sandbox paths
    assert 'one short paragraph beginning "What we could not check:"' in prompt and "What we checked" not in prompt
    assert "Nothing follows that paragraph. Never list files or show paths" in prompt
    # the plan is kept current
    assert "Call `todo_write` again each time a step finishes" in prompt
    # the backend is named as the job card names it
    assert 'is "an exact emulation on this server"' in prompt and 'is "Pasqal\'s cloud emulator"' in prompt
    assert "Pasqal's emu-sv emulator on this server" in prompt and "Pasqal's emu-mps emulator on this server" in prompt
    assert "Never call an emu-mps run exact" in prompt
    assert "the answer must say the run was approximate" in prompt
    # what runs where: Pasqal's emulators here up to the measured sizes, the cloud only when asked or too big unweighted
    assert f"up to {EMU_MAX_ATOMS} atoms" in prompt
    assert "only when the person asks for a run on Pasqal's cloud" in prompt
    assert (f"emu-sv up to {EMU_SV_MAX_ATOMS} atoms, emu-mps from {EMU_SV_MAX_ATOMS + 1} to {EMU_MAX_ATOMS}), and up "
            f"to {EMU_SPARSE_MAX_ATOMS} atoms on emu-mps when the conflicts are sparse, meaning each item conflicts "
            f"with at most {EMU_SPARSE_MAX_DEGREE} others on average" in prompt)
    assert f"A denser problem over {EMU_MAX_ATOMS} atoms is too crowded to emulate here in reasonable time" in prompt
    assert (f"A weighted problem over {EMU_SPARSE_MAX_ATOMS} atoms does not run on this server's emulators; unless the "
            "person asked for Pasqal's cloud, where it runs with the weights applied afterwards," in prompt)
    assert "{emu_max_atoms}" not in prompt and "{emu_" not in prompt
    # the verifier is reached through the SDK's own tool name
    assert "call the `Agent` tool, named exactly `Agent` with no prefix, with `subagent_type` set to `verifier`" in prompt
    assert orchestrator.VERIFIER == "verifier"
    # a weighted refusal is not the end of the quantum run
    assert "write a copy of the problem file without them" in prompt
    # every command has a label the inspector can show
    assert "Give every `bash` call a `description`" in prompt


def test_prompt_carries_the_standing_rules():
    prompt = " ".join(orchestrator.orchestrator_prompt(REPO).split())
    for phrase in ("say your reading of the question in one sentence", "within about 10 minutes",
                   "Never write a numerical dataset from memory", '"assumed"', "no backslash before a dollar sign",
                   "two to three significant figures", "at most four sentences", "draft, being checked",
                   "say what changed", "give it the answer file and the list of constraints",
                   "do not ask it to work out the answer again", "`quantum-fit`"):
        assert phrase in prompt, phrase
    assert ("Give counts exactly, keep enough digits in figures you compare to show the difference, and give other "
            "figures to two to three significant figures." in prompt)
    assert "a follow-up that leaves the recommendation unchanged" in prompt
    # a genuine core is run once the classical answer exists, not withheld because the classical solve closed it
    assert ("When the person's problem has a genuine core of the form \"choose items, some pairs cannot both be "
            "chosen\", at a size the tool takes, run it once the classical answer exists" in prompt)
    assert "without asking the person first" not in prompt
    assert "say that the quantum comparison will follow" not in prompt
    description = orchestrator.verifier_definition().description
    assert "the answer file and the list of constraints" in description
    assert "not to work out the answer again" in description


def test_verifier_checks_rather_than_solves():
    prompt = " ".join((PROMPTS / "verifier.md").read_text(encoding="utf-8").split())
    for phrase in ("at most once", "120 seconds", "never write a new exact solver", "about 5 minutes", "180 seconds",
                   "in the foreground, never with `&`"):
        assert phrase in prompt, phrase
    assert orchestrator.VERIFIER_BASH_MS == 180_000


def test_prompts_stay_short():
    assert len((PROMPTS / "orchestrator.md").read_text(encoding="utf-8").split()) <= 2300
    assert len((PROMPTS / "verifier.md").read_text(encoding="utf-8").split()) <= 500


def test_prompt_mentions_weight_label():
    assert "weight_label" in orchestrator.orchestrator_prompt(REPO)
    assert "weight_label" in quantum_runs.DESCRIPTIONS["run_quantum"]


def test_run_quantum_description_names_the_emulators():
    description = quantum_runs.DESCRIPTIONS["run_quantum"]
    backend = quantum_runs.SCHEMAS["run_quantum"]["properties"]["backend"]["description"]
    for part in ("emu-sv", "emu-mps", f"up to {EMU_MAX_ATOMS} atoms", f"to {EMU_SPARSE_MAX_ATOMS} atoms when the "
                 "conflicts are sparse", f"at most {EMU_SPARSE_MAX_DEGREE} others on average", "approximate",
                 f"Atoms closer than {EMU_MIN_UM:g} µm are refused",
                 "may place such a problem when its conflicts are sparse"):
        assert part in description, part
    assert "only when the person asks" in backend
    assert "\u2014" not in description and "\u2014" not in backend


def test_prompts_have_no_em_dash():
    for text in (orchestrator.orchestrator_prompt(REPO), (PROMPTS / "orchestrator.md").read_text(encoding="utf-8"),
                 (PROMPTS / "verifier.md").read_text(encoding="utf-8")):
        assert "\u2014" not in text


def test_no_haiku_anywhere():
    found = [p for p in (REPO / "qfit").rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and b"haiku" in p.read_bytes().lower()]
    assert found == []


def test_options_isolation(tmp_path):
    ws, store, quantum = host_parts(tmp_path)
    server = orchestrator.build_server(ws, store, quantum, lambda e: None, None)
    o = orchestrator.build_options("the prompt", server, {"ANTHROPIC_API_KEY": FAKE_KEY}, tmp_path / "cfg",
                                   tmp_path, PROFILE.max_budget_usd)
    assert (o.model, o.effort, o.max_budget_usd) == ("claude-opus-5-5", "high", 6.0)
    # a large map's picture from publish must not overflow one CLI message
    assert o.max_buffer_size >= 16 * 1024 * 1024
    assert o.system_prompt == "the prompt"
    assert o.tools == ["Agent"]
    assert o.allowed_tools == orchestrator.TOOL_NAMES + ["Agent"]
    assert TOOL_PREFIX + "skill" in o.allowed_tools
    assert o.disallowed_tools == DISALLOWED
    assert o.strict_mcp_config is True and o.skills == [] and o.setting_sources == []
    assert o.permission_mode == "dontAsk" and o.forward_subagent_text is True and o.verbatim_prompts is True
    assert o.mcp_servers == {"qfit": server} and server["name"] == "qfit"
    assert o.include_partial_messages is True
    assert list(o.agents) == [orchestrator.VERIFIER]
    verifier = o.agents[orchestrator.VERIFIER]
    assert (verifier.model, verifier.effort) == ("claude-opus-5-5", "high")
    assert verifier.tools == [TOOL_PREFIX + t for t in ("read", "glob", "grep", "bash")]
    assert verifier.prompt == (PROMPTS / "verifier.md").read_text(encoding="utf-8")
    assert o.cwd == tmp_path
    assert set(o.env) == ENV_KEYS
    assert o.env["ANTHROPIC_API_KEY"] == FAKE_KEY and o.env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "cfg")


def test_event_types_and_result_length():
    assert {"output", "fit", "quantum.job"} <= set(TYPES)
    assert Translator().max_result_text == 2000
    assert Translator(32_000).max_result_text == 32_000


def test_server_lists_its_tools(tmp_path):
    tools = orchestrator.build_tools(*host_parts(tmp_path), lambda e: None, None)
    assert [t.name for t in tools] == orchestrator.TOOLS
    assert orchestrator.TOOLS[-1] == "skill" and orchestrator.VERIFIER_TOOLS == ("read", "glob", "grep", "bash")
    assert orchestrator.TOOL_NAMES == [TOOL_PREFIX + n for n in orchestrator.TOOLS]
    assert all(t.description and t.input_schema["type"] == "object" for t in tools)


SKILLS_DIR = REPO / "qfit" / "agent" / "skills"
PLAYBOOK_PHRASES = {
    "quantum-fit": ("demonstration", "edges form", "sparse", "zero mismatches", "random", "natively", "31 to 40",
                    "never recall them"),
    "maps-and-charts": ("title", "grey", "half the minimum distance", "ruled_out_by", "distance_km", "chosen=", "key=",
                        "change=", "`highlight`", "`grey`", "three times the median"),
    "preparing-data": ("50 m", "polygon", "how many records"),
    "long-jobs": ("run_in_background", "nohup", "30 seconds", "90 seconds", "twice the estimate"),
}
PLAYBOOK_WORDS = {"maps-and-charts": 800, "quantum-fit": 670}


def test_long_jobs_judges_a_run_by_its_running_time():
    text = " ".join((SKILLS_DIR / "long-jobs.md").read_text(encoding="utf-8").split())
    # a run waiting for another session's run has not started, so only running_s is measured against the card
    assert "Judge the run against its card by `running_s` alone." in text
    assert ("While `waiting` is true, the run has not started because another session's run holds the emulator: tell "
            "the person once that it is waiting for another session's run, and never say that it is taking longer "
            "than usual.") in text
    # a cloud run queued at Pasqal never starts its running clock, so the limits fall back to elapsed_s
    assert "for such a run, apply the same two limits to `elapsed_s` instead." in text
    assert "When `running_s` passes the top of that range" in text
    assert "When `running_s` reaches twice the estimate, meaning twice the top of that range, stop waiting" in text
    assert "When `elapsed_s` passes" not in text and "When it reaches" not in text


async def test_skill_tool_reads_each_playbook(tmp_path):
    assert list(orchestrator.SKILLS) == ["quantum-fit", "maps-and-charts", "preparing-data", "long-jobs"]
    tools = {t.name: t for t in orchestrator.build_tools(*host_parts(tmp_path), lambda e: None, None)}
    schema = tools["skill"].input_schema
    assert schema["properties"]["name"]["enum"] == list(orchestrator.SKILLS) and schema["required"] == ["name"]
    for name in orchestrator.SKILLS:
        out = await tools["skill"].handler({"name": name})
        assert out == {"content": [{"type": "text", "text": (SKILLS_DIR / f"{name}.md").read_text(encoding="utf-8")}]}


def test_quantum_fit_quotes_the_limits_from_the_tool():
    text = (SKILLS_DIR / "quantum-fit.md").read_text(encoding="utf-8")
    # the limits come from the tool, never from memory or a copy in the playbook
    assert ("Quote the tool's limits, such as atoms per emulator, from the `run_quantum` description or its refusal; "
            "never recall them, because they change." in text)
    assert f"emu-sv up to {EMU_SV_MAX_ATOMS}" not in text and f"up to {EMU_SPARSE_MAX_ATOMS}" not in text
    assert "or that the tool calls too crowded, gets the classical answer" in text
    assert f"unweighted with {EMU_SPARSE_MAX_ATOMS + 1} to {quantum_runs.CLOUD_MAX_ATOMS} atoms" in text


async def test_skill_unknown_name(tmp_path):
    with pytest.raises(ToolError) as e:
        orchestrator.skill("graphs")
    assert str(e.value) == ("There is no playbook named graphs; the playbooks are quantum-fit, maps-and-charts, "
                            "preparing-data and long-jobs.")
    tools = {t.name: t.handler for t in orchestrator.build_tools(*host_parts(tmp_path), lambda e: None, None)}
    out = await tools["skill"]({"name": "graphs"})
    assert out["is_error"] and out["content"][0]["text"] == str(e.value)


def test_prompt_lists_every_playbook():
    prompt = orchestrator.orchestrator_prompt(REPO)
    assert "{skills}" not in prompt
    for name, when in orchestrator.SKILLS.items():
        assert f"- `{name}`: read it {when}." in prompt
    assert "- `quantum-fit`: read it before writing any quantum problem file, and before `record_fit`." in prompt


def test_playbooks_keep_their_rules():
    assert sorted(p.stem for p in SKILLS_DIR.glob("*.md")) == sorted(orchestrator.SKILLS)
    for name, phrases in PLAYBOOK_PHRASES.items():
        text = (SKILLS_DIR / f"{name}.md").read_text(encoding="utf-8")
        assert len(text.split()) <= PLAYBOOK_WORDS.get(name, 600), name
        assert "\u2014" not in text and "!" not in text, name
        for phrase in phrases:
            assert phrase in text, (name, phrase)


def test_quantum_fit_checks_apply_only_to_a_run():
    text = " ".join((SKILLS_DIR / "quantum-fit.md").read_text(encoding="utf-8").split())
    # with no run, the decision procedure decides and the sentence says why nothing ran
    assert ("When nothing ran, the decision procedure alone decides the verdict, and the four checks below do not "
            "apply." in text)
    assert "must still say plainly that no quantum run was made, and why" in text
    assert "When something ran, state these four checks before you call `record_fit`" in text
    assert text.index("When nothing ran") < text.index("When something ran") < text.index("1. The run was")
    # the random check compares best with best, scored the same way, on named fields
    assert "The best quantum sample at least matched the best random one, both scored the same way." in text
    assert "compare `best.weight` with `random_control.max` in the result file" in text
    assert "score random selections the same way, drawn at `random_control.density`" in text
    assert "random baseline" not in text
    # only a reduction that leaves nothing to decide stops a run; a classical optimum never does
    assert "If an exact reduction leaves nothing to decide" in text
    assert "never stop a reduction early to keep an instance to run" in text
    assert "is never a reason to skip a run" in text
    assert "classical solve already" not in text


async def test_content_handler_passes_blocks_and_errors(capsys):
    blocks = [{"type": "image", "data": "aGk=", "mimeType": "image/png"}]

    async def image(args):
        return blocks

    async def refuse(args):
        raise ToolError("Paths must be inside /workspace.")

    async def broken(args):
        raise RuntimeError("boom in /home/someone")

    async def plain(args):
        return {"ok": True}

    assert await orchestrator._content_handler("read", image)({}) == {"content": blocks}
    text = {"type": "text", "text": '{"ok": true}'}
    assert await orchestrator._content_handler("x", plain)({}) == {"content": [text]}
    refused = await orchestrator._content_handler("write", refuse)({})
    assert refused == {"content": [{"type": "text", "text": "Paths must be inside /workspace."}], "is_error": True}
    failed = await orchestrator._content_handler("bash", broken)({})
    assert failed["is_error"] and failed["content"][0]["text"] == "bash failed with an unexpected RuntimeError."
    assert "boom" in capsys.readouterr().err


async def test_long_bash_result_keeps_its_envelope():
    """A clipped bash result with non-ASCII text and many lines still reaches the inspector as whole JSON."""
    import json

    from claude_agent_sdk import UserMessage
    from claude_agent_sdk.types import ToolResultBlock, ToolUseBlock

    from qfit.agent.computer import clip

    line = 'Coût par dépôt "Nord": 12 400 €\n'
    out = {"output": clip(line * 2000), "exit_code": 1, "timed_out": False}

    async def bash(args):
        return out

    content = (await orchestrator._content_handler("bash", bash)({}))["content"]
    t = Translator(orchestrator.MAX_RESULT_TEXT)
    t.translate(UserMessage(content=[ToolUseBlock("u1", TOOL_PREFIX + "bash", {"command": "x"})]))
    [finished] = t.translate(UserMessage(content=[ToolResultBlock("u1", content)]))
    assert json.loads(finished.data["text"]) == out


async def test_quantum_status_reports_unknown_job(tmp_path):
    tools = {t.name: t.handler for t in orchestrator.build_tools(*host_parts(tmp_path), lambda e: None, None)}
    out = await tools["quantum_status"]({"job_id": "q9", "wait_s": 5})
    assert out["is_error"] and "q9" in out["content"][0]["text"]


async def test_quantum_status_waits_at_most_90_seconds(tmp_path, monkeypatch):
    assert orchestrator.MAX_WAIT_S == 90
    wait = quantum_runs.SCHEMAS["quantum_status"]["properties"]["wait_s"]
    assert "maximum" not in wait and "90 seconds" in wait["description"]
    assert "90 seconds" in quantum_runs.DESCRIPTIONS["quantum_status"]
    ws, store, quantum = host_parts(tmp_path)
    monkeypatch.setattr(quantum, "done", lambda job_id: threading.Event())  # a job that never finishes
    monkeypatch.setattr(quantum, "status", lambda job_id: {"job_id": job_id, "state": "running"})
    monkeypatch.setattr(orchestrator, "MAX_WAIT_S", 0.2)
    tools = {t.name: t.handler for t in orchestrator.build_tools(ws, store, quantum, lambda e: None, None)}
    t0 = time.monotonic()
    out = await tools["quantum_status"]({"job_id": "q1", "wait_s": 300})
    assert time.monotonic() - t0 < 1
    assert json.loads(out["content"][0]["text"])["state"] == "running"


async def test_verifier_bash_is_capped(tmp_path):
    asked = {"command": "x", "description": "d", "timeout": 600000, "run_in_background": True}

    async def updated(input):
        out = await orchestrator.cap_verifier_bash(input, "t1", None)
        specific = out["hookSpecificOutput"]
        assert (specific["hookEventName"], specific["permissionDecision"]) == ("PreToolUse", "allow")
        return specific["updatedInput"]

    capped = {"command": "x", "description": "d", "timeout": 180000, "run_in_background": False}
    assert await updated({"agent_type": "verifier", "agent_id": "a1", "tool_input": asked}) == capped
    assert await updated({"agent_id": "a1", "tool_input": asked}) == capped
    assert (await updated({"agent_id": "a1", "tool_input": {"command": "x", "description": "d"}}))["timeout"] == 180000
    assert (await updated({"agent_id": "a1", "tool_input": {**asked, "timeout": 60000}}))["timeout"] == 60000
    assert await orchestrator.cap_verifier_bash({"tool_input": asked}, "t1", None) == {}
    ws, store, quantum = host_parts(tmp_path)
    server = orchestrator.build_server(ws, store, quantum, lambda e: None, None)
    o = orchestrator.build_options("p", server, {"ANTHROPIC_API_KEY": FAKE_KEY}, tmp_path / "cfg", tmp_path, 1.0)
    [matcher] = o.hooks["PreToolUse"]
    assert matcher.matcher == "mcp__qfit__bash" and matcher.hooks == [orchestrator.cap_verifier_bash]


async def test_send_starts_a_new_quantum_turn(tmp_path, monkeypatch):
    s, _, _ = make_session(tmp_path, monkeypatch, [[INIT, result()], [result()]])
    without_docker(s, monkeypatch)
    await s.start()
    try:
        assert s.quantum.turn == 0 and s.quantum.published() is False
        await s.send("First")
        await s.send("Second")
        assert s.quantum.turn == 2
    finally:
        await s.close()


async def test_start_refuses_without_image(tmp_path, monkeypatch):
    s, _, clients = make_session(tmp_path, monkeypatch, [])
    monkeypatch.setattr(orchestrator, "image_ready", lambda: False)

    def never():
        raise AssertionError("nothing may be built or started")

    monkeypatch.setattr(container, "ensure_image", never)
    monkeypatch.setattr(s.workspace, "start", never)
    with pytest.raises(RuntimeError, match="The workspace image is not ready."):
        await s.start()
    assert clients == []
    await s.close()


async def test_seed_prefixes_first_message_only(tmp_path, monkeypatch):
    s, _, clients = make_session(tmp_path, monkeypatch, [[INIT, result()], [result()]], seed="We sized the fleet.")
    without_docker(s, monkeypatch)
    await s.start()
    await s.send("Now the depots.")
    await s.send("And the costs.")
    first, second = clients[0].queries[0], clients[0].queries[2]
    assert first.startswith("This session continues an earlier one, and its files are already in /workspace. What "
                            "happened before:\n\nWe sized the fleet.\n\nThe new message follows.\n\nNow the depots.")
    assert second.startswith("And the costs.") and "sized the fleet" not in second
    await s.close()


async def test_attach_starts_previews(tmp_path, monkeypatch):
    s, _, _ = make_session(tmp_path, monkeypatch, [[INIT, result()]])
    without_docker(s, monkeypatch)
    towns = tmp_path / "towns.csv"
    towns.write_text("town\nDerby\n")
    await s.start()
    try:
        await s.send("Which towns?", [towns])
        await until(lambda: list((s.workdir / "input-previews").glob("*/meta.json")))
        meta, = (s.workdir / "input-previews").glob("*/meta.json")
        assert json.loads(meta.read_text())["previews"] == {"sheets": True}
    finally:
        await s.close()


async def test_close_waits_for_previews_before_removing_the_container(tmp_path, monkeypatch):
    s, _, _ = make_session(tmp_path, monkeypatch, [[INIT, result()]])
    without_docker(s, monkeypatch)
    order = []

    def slow(*a):
        time.sleep(0.5)
        order.append("preview")

    monkeypatch.setattr(orchestrator.outputs, "make_input_preview", slow)
    monkeypatch.setattr(s.workspace, "remove", lambda: order.append("remove"))
    towns = tmp_path / "towns.csv"
    towns.write_text("town\nDerby\n")
    await s.start()
    await s.send("Which towns?", [towns])
    await s.close()
    assert order == ["preview", "remove"]


async def test_start_copies_reference_and_attaches_inputs(tmp_path, monkeypatch, image):
    s, events, clients = make_session(tmp_path, monkeypatch, [[INIT, result()]])
    csv = tmp_path / "depots.csv"
    csv.write_text("a,b\n1,2\n")
    try:
        await s.start()
        assert s.workspace.running()
        await s.send("Where should the depots go?", [csv])
        assert (s.workspace.root / "inputs" / "depots.csv").read_text() == "a,b\n1,2\n"
        assert (s.workspace.root / "reference" / "what-pasqal-can-solve.md").read_bytes() == REFERENCE.read_bytes()
        assert "depots.csv (attached with this message)" in clients[0].queries[0]
        assert s.inputs == s.workdir / "workspace" / "inputs"
    finally:
        await s.close()
    assert [e.type for e in events][-2:] == ["session.cost", "session.finished"]


async def test_close_removes_container(tmp_path, monkeypatch, image):
    s, _, clients = make_session(tmp_path, monkeypatch, [[INIT, result()]])
    try:
        await s.start()
        assert s.workspace.running()
        config_dir = s.config_dir
    finally:
        await s.close()
    assert not s.workspace.running() and clients[0].disconnected and not config_dir.exists()
    names = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^{s.workspace.name}$"], capture_output=True,
                           text=True).stdout
    assert names.strip() == ""


async def until(cond, timeout=10.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def turns_ended(events, n):
    """Events reach the handler through the session's queue, so a finished send may not have delivered them yet."""
    await until(lambda: sum(e.type in ("session.finished", "session.error") for e in events) >= n)


def stopped_turn(reason="aborted_streaming", is_error=True):
    return [INIT, AssistantMessage([TextBlock("Working on it")], "m"), WAIT_FOR_INTERRUPT,
            UserMessage([TextBlock("[Request interrupted by user]")]), interrupted(reason, is_error)]


@pytest.mark.parametrize("reason, is_error", [("aborted_streaming", True), ("aborted_tools", True),
                                              ("aborted_streaming", False)])
async def test_stop_ends_the_turn_not_the_session(tmp_path, monkeypatch, reason, is_error):
    turns = [stopped_turn(reason, is_error), [AssistantMessage([TextBlock("Next")], "m"), result()]]
    s, events, clients = make_session(tmp_path, monkeypatch, turns)
    without_docker(s, monkeypatch)
    await s.start()
    try:
        task = asyncio.create_task(s.send("Go"))
        await until(lambda: any(e.type == "agent.text" for e in events))
        assert await s.interrupt() is True
        assert await s.interrupt() is True and clients[0].interrupts == 1
        await task
        await turns_ended(events, 1)
        cost, end = events[-2:]
        assert cost.type == "session.cost" and cost.data["total_cost_usd"] == 0.07
        assert end.type == "session.finished" and end.data == {"stopped": True}
        assert "session.error" not in [e.type for e in events]
        assert s.ended is None and s.last_turn_stopped and s.cost_usd == 0.07
        await s.send("Again")
        await turns_ended(events, 2)
        assert events[-1].type == "session.finished" and events[-1].data == {}
        assert s.last_turn_stopped is False and s.ended is None
    finally:
        await s.close()


async def test_aborted_result_without_stop_is_an_error(tmp_path, monkeypatch):
    s, events, _ = make_session(tmp_path, monkeypatch, [[INIT, interrupted()]])
    without_docker(s, monkeypatch)
    await s.start()
    try:
        await s.send("Go")
        await turns_ended(events, 1)
        assert events[-1].type == "session.error" and s.ended == "error_during_execution"
        assert not s.last_turn_stopped
    finally:
        await s.close()


async def test_interrupt_outside_a_turn_does_nothing(tmp_path, monkeypatch):
    s, events, clients = make_session(tmp_path, monkeypatch, [[INIT, result()], [result(cost=0.08)]])
    without_docker(s, monkeypatch)
    await s.start()
    try:
        await s.send("Go")
        assert await s.interrupt() is False and clients[0].interrupts == 0
        await s.send("Again")
        await turns_ended(events, 2)
        assert events[-1].type == "session.finished" and events[-1].data == {} and s.cost_usd == 0.08
    finally:
        await s.close()


async def test_stop_leaves_the_quantum_runs_alone(tmp_path, monkeypatch):
    s, events, clients = make_session(tmp_path, monkeypatch, [stopped_turn()])
    without_docker(s, monkeypatch)
    await s.start()
    try:
        task = asyncio.create_task(s.send("Go"))
        await until(lambda: clients[0].waiting)
        for area in ("work", "quantum"):
            (s.workspace.root / area).mkdir(parents=True, exist_ok=True)
        nodes = [{"id": i, "x": x, "y": 0.0, "weight": w} for i, x, w in zip("abc", (0.0, 1.0, 2.0), (1, 3, 1))]
        (s.workspace.root / "work" / "p.json").write_text(json.dumps(
            {"name": "Path", "objective": "Pick", "nodes": nodes, "conflict": {"kind": "distance", "radius": 1.5}}))
        assert s.quantum.start("/workspace/work/p.json", shots=100)["job_id"] == "q1"
        assert await s.interrupt() is True
        await task
        await turns_ended(events, 1)
        assert [e.data for e in events if e.type == "session.finished"] == [{"stopped": True}]
        assert s.last_turn_stopped
        assert await asyncio.to_thread(s.quantum.done("q1").wait, 60)
        assert s.quantum.status("q1")["state"] == "done"
    finally:
        await s.close()


class FailingInterrupt(StubClient):
    """The control request fails, and the turn carries on to its own end."""

    error: Exception = ClaudeSDKError("Control request failed")

    async def interrupt(self):
        await super().interrupt()
        raise self.error


@pytest.mark.parametrize("error", [ClaudeSDKError("Control request failed"),
                                   Exception("Control request timeout: interrupt")])  # what the SDK raises
async def test_interrupt_that_fails_returns_false(tmp_path, monkeypatch, capsys, error):
    monkeypatch.setattr(FailingInterrupt, "error", error)
    turns = [[INIT, AssistantMessage([TextBlock("Working on it")], "m"), WAIT_FOR_INTERRUPT, result()]]
    s, events, clients = make_session(tmp_path, monkeypatch, turns, stub=FailingInterrupt)
    without_docker(s, monkeypatch)
    await s.start()
    try:
        task = asyncio.create_task(s.send("Go"))
        await until(lambda: clients[0].waiting)
        assert await s.interrupt() is False
        await task
        await turns_ended(events, 1)
        assert events[-1].type == "session.finished" and events[-1].data == {}
        assert s.ended is None and not s.last_turn_stopped
        assert "Control request" in capsys.readouterr().err
    finally:
        await s.close()
