"""A session: one agent with a workspace computer, publishing, quantum runs and a verifier."""
import asyncio
import json
import os
import stat
import time
import traceback
from collections.abc import Awaitable, Callable
from importlib.resources import files
from pathlib import Path

from claude_agent_sdk import (AgentDefinition, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, McpSdkServerConfig,
                              SdkMcpTool, create_sdk_mcp_server)

from qfit.agent import computer, outputs, quantum_runs, session
from qfit.agent.config import PROFILE
from qfit.agent.container import Workspace, image_ready
from qfit.agent.events import TOOL_PREFIX, AgentEvent, Translator
from qfit.agent.outputs import ArtifactStore, Render
from qfit.agent.quantum_runs import (EMU_MAX_ATOMS, EMU_SPARSE_MAX_ATOMS, EMU_SPARSE_MAX_DEGREE,
                                     EMU_SV_MAX_ATOMS, QuantumConfig, QuantumRuns)
from qfit.agent.session import DISALLOWED_TOOLS, AgentSession, isolated_env
from qfit.agent.errors import ToolError

TOOLS = ["bash", "read", "write", "edit", "glob", "grep", "todo_write", "publish", "record_fit", "run_quantum",
                 "quantum_status", "skill"]
TOOL_NAMES = [TOOL_PREFIX + n for n in TOOLS]
VERIFIER = "verifier"
VERIFIER_TOOLS = ("read", "glob", "grep", "bash")
MODEL = "claude-opus-5-5"
EFFORT = "high"
# The tools clip their own output at 30,000 characters; the margin keeps a clipped bash result's JSON whole after its
# newlines and quotes are escaped, so the inspector can still read its exit code.
MAX_RESULT_TEXT = 40_000
# publish answers with a picture of the output, and a large map's picture can pass the SDK's 1 MB default for one
# message from the CLI, which ends the session with a CLIJSONDecodeError
MAX_MESSAGE_BYTES = 32 * 1024 * 1024
REFERENCE = Path("docs/reference/what-pasqal-can-solve.md")
PROCEDURE_HEADING = "## 6. Decision procedure"
MAX_WAIT_S = 90
# The verifier's commands run in the foreground and stop after three minutes, so a check never outlasts the answer.
VERIFIER_BASH_MS = 180_000
# The playbooks the agent reads by name, each with the moment it should read it.
SKILLS = {"quantum-fit": "before writing any quantum problem file, and before `record_fit`",
          "maps-and-charts": "before publishing any map, chart or table",
          "preparing-data": "before solving on a file with location, category or text fields",
          "long-jobs": "before any command that may take over a minute"}
SKILL_SCHEMA = {"type": "object", "properties": {"name": {"type": "string", "enum": list(SKILLS),
                                                          "description": "The playbook to read."}},
                "required": ["name"], "additionalProperties": False}
SKILL_DESCRIPTION = "Read one of the playbooks your instructions list, by name, when the situation it names arises."
SEED = ("This session continues an earlier one, and its files are already in /workspace. What happened before:\n\n"
        "{seed}\n\nThe new message follows.\n\n")


def _error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _prompt_file(name: str) -> str:
    return files("qfit.agent").joinpath("prompts", name).read_text(encoding="utf-8")


def skill(name: str) -> list[dict]:
    if name not in SKILLS:
        names = list(SKILLS)
        raise ToolError(f"There is no playbook named {name}; the playbooks are {', '.join(names[:-1])} and "
                        f"{names[-1]}.")
    text = files("qfit.agent").joinpath("skills", f"{name}.md").read_text(encoding="utf-8")
    return [{"type": "text", "text": text}]


def orchestrator_prompt(repo: Path) -> str:
    reference = (Path(repo) / REFERENCE).read_text(encoding="utf-8")
    procedure = reference[reference.index(PROCEDURE_HEADING):].strip()
    listing = "\n".join(f"- `{name}`: read it {when}." for name, when in SKILLS.items())
    text = _prompt_file("orchestrator.md")
    for key, value in {"emu_sv_max_atoms": EMU_SV_MAX_ATOMS, "emu_mps_min_atoms": EMU_SV_MAX_ATOMS + 1,
                       "emu_max_atoms": EMU_MAX_ATOMS, "emu_sparse_max_atoms": EMU_SPARSE_MAX_ATOMS,
                       "emu_sparse_max_degree": EMU_SPARSE_MAX_DEGREE, "skills": listing,
                       "decision_procedure": procedure}.items():  # the reference text goes in last, untouched
        text = text.replace("{" + key + "}", str(value))
    return text


def verifier_definition() -> AgentDefinition:
    return AgentDefinition(
        description=("Ask it to check the formulation and the result of an optimisation before the final answer. Give "
                     "it the answer file and the list of constraints, with where the data and the scripts are and "
                     "what the objective is, and ask it not to work out the answer again."),
        prompt=_prompt_file("verifier.md"), tools=[TOOL_PREFIX + t for t in VERIFIER_TOOLS], model=MODEL,
        effort=EFFORT)


async def cap_verifier_bash(input: dict, tool_use_id: str | None, context) -> dict:
    """A PreToolUse hook on bash. Built-in agents are off and Agent(fork) is disallowed, so any call from a sub-agent
    is the verifier's, even when the hook input does not name its type."""
    if not (input.get("agent_type") == VERIFIER or "agent_id" in input):
        return {}
    asked = input["tool_input"]
    timeout = min(asked.get("timeout") or VERIFIER_BASH_MS, VERIFIER_BASH_MS)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": {**asked, "timeout": timeout, "run_in_background": False}}}


def _content_handler(name: str, run: Callable[[dict], Awaitable[dict | list]]) -> Callable[[dict], Awaitable[dict]]:
    async def handler(args: dict) -> dict:
        try:
            out = await run(args)
        except ToolError as e:
            return _error(str(e))
        except Exception as e:  # the message can name host paths, so only the log sees it
            traceback.print_exc()
            return _error(f"{name} failed with an unexpected {type(e).__name__}.")
        return {"content": out if isinstance(out, list) else [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
    return handler


def build_tools(ws: Workspace, store: ArtifactStore, quantum: QuantumRuns, emit: Callable[[AgentEvent], None],
                render: Render | None) -> list[SdkMcpTool]:
    def blocking(fn, *first):
        return lambda args: asyncio.to_thread(fn, *first, **args)

    async def record_fit(args: dict) -> dict:
        return outputs.record_fit(emit, **args)

    async def quantum_status(args: dict) -> dict:
        """Waits on the event loop, so a long wait never holds a worker thread the other tools need."""
        job_id = args["job_id"]
        done = quantum.done(job_id)
        end = time.monotonic() + min(max(args.get("wait_s", 0), 0), MAX_WAIT_S)
        while not done.is_set() and (left := end - time.monotonic()) > 0:
            await asyncio.sleep(min(0.1, left))
        return quantum.status(job_id)

    async def read_skill(args: dict) -> list[dict]:
        return skill(args["name"])

    runs = {name: blocking(fn, ws) for name, fn in computer.TOOLS.items()}
    runs["publish"] = lambda args: outputs.publish(ws, store, emit, render=render, **args)
    runs["record_fit"] = record_fit
    runs["run_quantum"] = blocking(quantum.start)
    runs["quantum_status"] = quantum_status
    runs["skill"] = read_skill
    descriptions = (computer.DESCRIPTIONS | outputs.DESCRIPTIONS | quantum_runs.DESCRIPTIONS
                    | {"skill": SKILL_DESCRIPTION})
    schemas = computer.SCHEMAS | outputs.SCHEMAS | quantum_runs.SCHEMAS | {"skill": SKILL_SCHEMA}
    return [SdkMcpTool(name, descriptions[name], schemas[name], _content_handler(name, runs[name]))
            for name in TOOLS]


def build_server(ws: Workspace, store: ArtifactStore, quantum: QuantumRuns,
                 emit: Callable[[AgentEvent], None], render: Render | None) -> McpSdkServerConfig:
    return create_sdk_mcp_server(name="qfit", tools=build_tools(ws, store, quantum, emit, render))


def build_options(prompt: str, server: McpSdkServerConfig, keys: dict[str, str], config_dir: Path, cwd: Path,
                  max_budget_usd: float) -> ClaudeAgentOptions:
    """Only these tools and the verifier, with no host settings, skills, MCP servers or built-in tools, and prompts
    delivered as written. Partial messages let the reply stream to viewers."""
    return ClaudeAgentOptions(
        model=MODEL, effort=EFFORT, system_prompt=prompt, tools=["Agent"], allowed_tools=TOOL_NAMES + ["Agent"],
        disallowed_tools=DISALLOWED_TOOLS, mcp_servers={"qfit": server}, strict_mcp_config=True, skills=[],
        setting_sources=[], permission_mode="dontAsk", agents={VERIFIER: verifier_definition()},
        forward_subagent_text=True, max_budget_usd=max_budget_usd, cwd=cwd, verbatim_prompts=True,
        include_partial_messages=True, env=isolated_env(keys, config_dir), max_buffer_size=MAX_MESSAGE_BYTES,
        hooks={"PreToolUse": [HookMatcher(matcher=TOOL_PREFIX + "bash", hooks=[cap_verifier_bash])]})


class WorkspaceSession(AgentSession):
    """One session: its folder holds the workspace the container mounts and the published artifacts."""

    def __init__(self, dir: Path, on_event: Callable[[AgentEvent], None], repo: Path, quantum: QuantumConfig,
                 session_id: str, workspace_label: str, render: Render | None = None, seed: str = "",
                 max_budget_usd: float = PROFILE.max_budget_usd,
                 client_factory: Callable[[ClaudeAgentOptions], ClaudeSDKClient] = ClaudeSDKClient,
                 api_key: str | None = None):
        dir = Path(dir)
        super().__init__(dir, dir / "workspace" / "inputs", on_event, max_budget_usd, client_factory)
        self._translator = Translator(MAX_RESULT_TEXT)
        self.repo, self.render, self.seed = Path(repo), render, seed
        self.workspace = Workspace(dir / "workspace", f"qfit-ws-{session_id}", workspace_label)
        self.store = ArtifactStore(dir / "artifacts", f"/api/sessions/{session_id}/artifacts")
        self.quantum = QuantumRuns(self.workspace, quantum, self._bus.emit,
                                   published=lambda: bool(self.store.records()))
        self._previewing: set[asyncio.Task] = set()
        self._api_key = api_key  # the person's own key, kept only here and never written anywhere

    def _copy_reference(self) -> None:
        folder = self.workspace.root / "reference"
        if not stat.S_ISDIR(os.lstat(folder).st_mode):  # never write through a planted symlink
            raise RuntimeError("The workspace reference folder is not a real folder.")
        data = (self.repo / REFERENCE).read_bytes()
        fd = os.open(folder / REFERENCE.name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    async def _connect_options(self) -> ClaudeAgentOptions:
        if not await asyncio.to_thread(image_ready):
            raise RuntimeError("The workspace image is not ready.")
        keys = {"ANTHROPIC_API_KEY": self._api_key} if self._api_key else session.load_keys()
        prompt = orchestrator_prompt(self.repo)
        await asyncio.to_thread(self.workspace.start)
        self._copy_reference()
        server = build_server(self.workspace, self.store, self.quantum, self._bus.emit, self.render)
        return build_options(prompt, server, keys, self._new_config_dir(), self.workdir, self.max_budget_usd)

    def _attach(self, files: list[Path]) -> list[str]:
        """Attach the files, and start making a preview of each so the person can open it at once and after the
        session ends."""
        names = super()._attach(files)
        for name in names:
            task = asyncio.get_running_loop().create_task(self._preview(name))
            self._previewing.add(task)
            task.add_done_callback(self._previewing.discard)
        return names

    async def _preview(self, name: str) -> None:
        try:
            await asyncio.to_thread(outputs.make_input_preview, self.workdir, name, self.workspace)
        except Exception:  # a preview never stops a turn
            traceback.print_exc()

    def _first_message(self, text: str) -> str:
        return SEED.format(seed=self.seed) + text if self.seed else text

    async def send(self, text: str, files: list[Path] = []) -> None:
        self.quantum.new_turn()
        await super().send(text, files)

    async def close(self) -> None:
        try:
            if self._previewing:  # a preview still converting would start the container again once it is removed
                await asyncio.wait(self._previewing, timeout=outputs.PREVIEW_TIMEOUT_S)
            await asyncio.to_thread(self.quantum.close)
            await asyncio.to_thread(self.workspace.remove)
        finally:
            await super().close()
