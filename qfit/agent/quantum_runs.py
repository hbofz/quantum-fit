"""Quantum runs for sessions: choosing an emulator, running in the background and writing honest results."""
import json
import math
import os
import posixpath
import stat
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qfit.agent.computer import _schema
from qfit.agent.container import Workspace, confined_open, to_container
from qfit.agent.events import ORCHESTRATOR, AgentEvent
from qfit.agent.errors import ToolError
from qfit.quantum import placement
from qfit.quantum.decode import best_sample, random_control
from qfit.quantum.emulator import CountsCache, Emulator
from qfit.quantum.placement import (APPROXIMATE, EMBEDDED, EMU_MIN_UM, EMU_SETTINGS, MAX_NODES, UNWEIGHTED,
                                    WEIGHTED_AFTER, WEIGHTED_LOCAL, LocalEmulator, PasqalEmulator, build_sequence,
                                    embed_problem, instance_of, min_spacing, parse_problem, repaired_sets,
                                    run_record)
from qfit.quantum.register import EmbeddingError, fresnel_check

LOCAL_MAX_ATOMS = 14
# Up to this many atoms, the closest pair must be at least this many µm apart for the local exact emulator. Close atoms
# make the solve stiff: weighted runs of 500 shots on this server took 17 s for 12 atoms at 3.5 µm, 196 s for 12 at
# 1.5 µm, 47 s for 13 at 3.0, 129 s for 13 at 2.5, 30 to 60 s for 14 at 4.5 or more, and 295 s for 14 at 3.1. These
# limits keep a run near a minute, inside a 90 s budget when another session shares the machine.
LOCAL_MIN_SPACING_UM = ((8, 0.0), (12, 2.5), (13, 3.0), (14, 4.5))
# Without weights the same registers often solve faster, but not always: unweighted runs of 500 shots took 6 to 10 s for
# 10 atoms at 2.0 to 2.5 µm (71 s for one sparse layout at 2.0, 154 s at 1.6), 44 s for 12 at 2.0 but 109 s for a
# denser 12 at 2.5 and 26 s at 2.95, 84 s for 13 at 2.95 (over 600 s at 2.0) and 108 s for 14 at 3.0. So up to 10
# atoms the limit is looser than with weights, and from 11 atoms it follows those measurements.
UNWEIGHTED_MIN_SPACING_UM = ((8, 0.0), (10, 2.0), (12, 2.9), (13, 3.0), (14, 4.5))
CLOUD_MAX_ATOMS = 40
# With Pasqal's emulators on this server: emu-sv, exact, up to this many atoms, then emu-mps up to EMU_MAX_ATOMS, and
# up to EMU_SPARSE_MAX_ATOMS when the average conflict degree (2 x pairs / items) is at most EMU_SPARSE_MAX_DEGREE.
# Copied from emu_sweep_results.json (emu_sv_max_atoms, emu_max_atoms and emu_mps_sparse), as are the ranges below.
EMU_SV_MAX_ATOMS = 16
EMU_MAX_ATOMS = 25
EMU_SPARSE_MAX_ATOMS = 30
EMU_SPARSE_MAX_DEGREE = 4
EMU_SPARSE_EXPECTED_S = (110, 420)
DEFAULT_SHOTS = 500
BACKENDS = ("auto", "local", "cloud")
EMULATORS = {"local": "QuTiP exact", "cloud": "EMU_MPS"}
BACKEND_OF = {"emu-sv": "local", "emu-mps": "local", "QuTiP exact": "local", "EMU_MPS": "cloud"}
EXPECTED_S = {"emu-sv": (5, 240), "emu-mps": (110, 420), "QuTiP exact": (3, 90), "EMU_MPS": (120, 1500)}
MAX_PROBLEM_BYTES = 5 * 1_048_576
TOP_COUNTS = 256
TOP_SAMPLES = 20
RECORD_VIEW = ("job_id", "backend", "emulator", "approximate", "settings", "batch_id", "atoms", "shots", "timings",
               "replayed", "facts", "record")

TOO_BIG = ("This problem needs {n} atoms, more than the emulators here can run faithfully (14 with weights on the "
           "local exact emulator, 40 without weights on the cloud emulator). Solve it classically, or run a smaller "
           "core of it.")
WEIGHTED_TOO_BIG = ("Weighted problems run faithfully only on the local exact emulator, which takes up to 14 "
                    "atoms; this one has {n}. Run it on the cloud emulator without weights (backend \"cloud\"; the weights are "
                    "applied afterwards), or solve it classically.")
LOCAL_TOO_BIG = "The local exact emulator takes up to 14 atoms; this problem has {n}."
TOO_SLOW = ("Exact emulation of this {n}-atom problem with its weights would take too long on this server, because some "
            "of its atoms sit very close together. It can still run without the weights: write a copy of the problem "
            "file without them and run that, then score every sample with the weights afterwards in your own code.")
TOO_SLOW_NO_CLOUD = ("Exact emulation of this {n}-atom problem would take too long on this server, because some of its "
                     "atoms sit very close together, and the cloud emulator cannot take it right now, so it was not "
                     "run.")
SLOW_NOTE = ("Some atoms sit too close together for a quick exact emulation on this server, so this run went to Pasqal's "
             "cloud emulator.")
CLOUD_OFF = "The cloud emulator is not available on this site right now."
CAP_REACHED = ("Cloud emulator runs are paused because the site has used its {max} runs. Problems of up to 14 atoms "
               "still run on the local exact emulator.")
CAP_NOTE = "Larger cloud runs are paused by the site's limit; this one ran on the local exact emulator."
_EMU_SIZES = (f"up to {EMU_MAX_ATOMS} atoms, or {EMU_SPARSE_MAX_ATOMS} when each item conflicts with at most "
              f"{EMU_SPARSE_MAX_DEGREE} others on average")
SPLIT_NOT_YET = ("Pasqal's method for problems this size splits them into emulator-sized pieces; this version of the "
                 "site does not do that yet.")
EMU_TOO_BIG = ("This problem needs {n} atoms, more than the emulators here can run (Pasqal's emulators on this server "
               f"take {_EMU_SIZES}, and Pasqal's cloud emulator takes {CLOUD_MAX_ATOMS} without weights). Solve it "
               "classically, or run a smaller core of it. " + SPLIT_NOT_YET)
EMU_WEIGHTED_TOO_BIG = ("This weighted problem needs {n} atoms. Pasqal's emulators on this server take "
                        f"{_EMU_SIZES}, and the cloud emulator cannot apply weights, so it was not run on an emulator. "
                        "The classical answer stands; a smaller core of it can still run here. " + SPLIT_NOT_YET)
EMU_LOCAL_TOO_BIG = f"Pasqal's emulators on this server take {_EMU_SIZES}; this problem has {{n}}."
EMU_CAP_REACHED = ("Cloud emulator runs are paused because the site has used its {max} runs. Problems of "
                   f"{_EMU_SIZES}, still run on this server.")
EMU_CROWDED = ("This problem needs {n} atoms and each of its items conflicts with {degree:.1f} others on average, so "
               "it is too crowded to emulate on this server in reasonable time: above "
               f"{EMU_MAX_ATOMS} atoms, Pasqal's emulators here take only problems whose items conflict with at most "
               f"{EMU_SPARSE_MAX_DEGREE} others on average. The classical answer stands.")
CLOUD_BUSY = "A cloud emulator run from this request is still queued or running, and one request sends at most one."
CLOUD_FIRST = "Publish the classical answer before sending a run to Pasqal's cloud emulator."

_cap_lock = threading.Lock()


class JobCap:
    """The site's cloud job limit: jobs already in the log plus reservations for jobs about to be submitted."""

    def __init__(self, jobs_log: Path, max_jobs: int):
        self.jobs_log, self.max_jobs = Path(jobs_log), max_jobs
        self._held = 0

    def used(self) -> int:
        try:
            return sum(1 for line in self.jobs_log.read_text().splitlines() if line.strip())
        except FileNotFoundError:
            return 0

    def reserve(self) -> bool:
        with _cap_lock:
            if self.used() + self._held >= self.max_jobs:
                return False
            self._held += 1
            return True

    def release(self) -> None:
        with _cap_lock:
            self._held = max(self._held - 1, 0)


@dataclass
class QuantumConfig:
    cache: CountsCache
    jobs_log: Path
    cap: JobCap
    make_client: Callable[[], Any] | None
    deadline_s: float = 7200
    poll_s: float = 10.0
    emu_python: str | None = None  # the Python of Pasqal's emulator environment; None runs QuTiP locally instead


def local_fast_enough(atoms: int, spacing_um: float, weighted: bool = True) -> bool:
    """Whether the local exact emulator finishes this register in about a minute; see LOCAL_MIN_SPACING_UM and
    UNWEIGHTED_MIN_SPACING_UM."""
    table = LOCAL_MIN_SPACING_UM if weighted else UNWEIGHTED_MIN_SPACING_UM
    return any(atoms <= n and spacing_um >= need for n, need in table)


def choose_backend(atoms: int, weighted: bool, requested: str, cloud_ok: bool, cap_ok: bool, cached: bool = False,
                   *, max_jobs: int = 0, spacing_um: float = math.inf) -> tuple[str, bool, str]:
    """(backend, weights_used, note), or a ToolError saying why the problem cannot run as asked. spacing_um is the
    closest pair of atoms; a register too slow to emulate exactly goes to the cloud when it has no weights, even when
    the local emulator was asked for, and a weighted one is refused with the way to run it without its weights."""
    if requested not in BACKENDS:
        raise ToolError('backend must be "auto", "local" or "cloud".')
    fast = local_fast_enough(atoms, spacing_um, weighted)
    if requested == "local" and atoms > LOCAL_MAX_ATOMS:
        raise ToolError(LOCAL_TOO_BIG.format(n=atoms))
    if requested != "cloud" and atoms <= LOCAL_MAX_ATOMS:
        if fast:
            return "local", weighted, "" if cap_ok or requested == "local" else CAP_NOTE
        if weighted:
            raise ToolError(TOO_SLOW.format(n=atoms))
        if not (cached or cloud_ok and cap_ok):
            raise ToolError(TOO_SLOW_NO_CLOUD.format(n=atoms))
        return "cloud", False, SLOW_NOTE
    if atoms > CLOUD_MAX_ATOMS:
        raise ToolError(TOO_BIG.format(n=atoms))
    if requested == "auto" and weighted:
        raise ToolError(WEIGHTED_TOO_BIG.format(n=atoms))
    if not cached:  # a cached cloud answer replays without a login or a job
        if not cloud_ok:
            raise ToolError(CLOUD_OFF)
        if not cap_ok:
            raise ToolError(CAP_REACHED.format(max=max_jobs))
    return "cloud", False, ""


def choose_engine(atoms: int, weighted: bool, requested: str, cloud_ok: bool, cap_ok: bool, cached: bool = False,
                  *, max_jobs: int = 0, spacing_um: float = math.inf, emu: bool = False,
                  degree: float = 0.0) -> tuple[str, bool, str]:
    """(engine, weights_used, note), or a ToolError. With emu, Pasqal's emulators on this server take every problem
    up to EMU_MAX_ATOMS unless the cloud is asked for, and up to EMU_SPARSE_MAX_ATOMS when the average conflict degree
    is at most EMU_SPARSE_MAX_DEGREE; a denser problem of that size is refused. Spacing does not matter, since the
    placement already kept the floor. Without emu, choose_backend."""
    if requested not in BACKENDS:
        raise ToolError('backend must be "auto", "local" or "cloud".')
    if not emu:
        backend, weights_used, note = choose_backend(atoms, weighted, requested, cloud_ok, cap_ok, cached,
                                                     max_jobs=max_jobs, spacing_um=spacing_um)
        return EMULATORS[backend], weights_used, note
    if atoms > CLOUD_MAX_ATOMS:
        raise ToolError(EMU_TOO_BIG.format(n=atoms))
    if requested != "cloud" and atoms <= EMU_MAX_ATOMS:
        return "emu-sv" if atoms <= EMU_SV_MAX_ATOMS else "emu-mps", weighted, ""
    if requested != "cloud" and atoms <= EMU_SPARSE_MAX_ATOMS:
        if degree > EMU_SPARSE_MAX_DEGREE:
            raise ToolError(EMU_CROWDED.format(n=atoms, degree=degree))
        return "emu-mps", weighted, ""
    if requested == "local":
        raise ToolError(EMU_LOCAL_TOO_BIG.format(n=atoms))
    if requested == "auto" and weighted:
        raise ToolError(EMU_WEIGHTED_TOO_BIG.format(n=atoms))
    if not cached:  # a cached cloud answer replays without a login or a job
        if not cloud_ok:
            raise ToolError(CLOUD_OFF)
        if not cap_ok:
            raise ToolError(EMU_CAP_REACHED.format(max=max_jobs))
    return "EMU_MPS", False, ""


class _Plain(Exception):
    """A failure whose message is already the sentence the person reads."""


class QuantumRuns:
    """One session's quantum jobs, each on its own daemon thread."""

    def __init__(self, ws: Workspace, config: QuantumConfig, emit: Callable[[AgentEvent], None],
                 published: Callable[[], bool] = lambda: True):
        self.ws, self.config, self.emit, self.published = ws, config, emit, published
        self.turn = 0  # the person's requests so far; a request sends at most one cloud run
        self._lock = threading.Lock()
        self._starting = threading.Lock()  # one start at a time, so two calls cannot both pass the cloud rules
        self._cloud_turn: dict[str, int] = {}  # job id -> the turn a submitted cloud job started in
        self._stop = threading.Event()
        self._jobs: dict[str, dict] = {}  # job id -> the latest quantum.job event data
        self._started: dict[str, float] = {}
        self._running: dict[str, float] = {}  # job id -> when it first reported running
        self._done: dict[str, threading.Event] = {}
        self._threads: list[threading.Thread] = []
        self._count = 0

    def new_turn(self) -> None:
        self.turn += 1

    def start(self, problem_path: str, backend: str = "auto", shots: int = DEFAULT_SHOTS) -> dict:
        with self._starting:
            return self._start(problem_path, backend, shots)

    def _start(self, problem_path: str, backend: str, shots: int) -> dict:
        if isinstance(shots, bool) or not isinstance(shots, int) or not 100 <= shots <= 1000:
            raise ToolError("shots must be a whole number from 100 to 1000.")
        path = to_container(problem_path)
        data = confined_open(self.ws.root, posixpath.relpath(path, "/workspace"), MAX_PROBLEM_BYTES)
        try:
            problem = parse_problem(json.loads(data))
        except ValueError as e:
            raise ToolError(f"{path} is not a valid problem file: {e}") from None
        atoms = len(problem.ids)
        emu = self.config.emu_python is not None
        if atoms > CLOUD_MAX_ATOMS:
            raise ToolError((EMU_TOO_BIG if emu else TOO_BIG).format(n=atoms))
        try:
            emb = embed_problem(problem)
        except EmbeddingError as e:
            raise ToolError(f"The problem could not be placed as atoms: {e}.") from None
        weighted = problem.weights is not None
        unweighted = build_sequence(emb, None)
        cfg, cap = self.config, self.config.cap
        cloud = Emulator(None, emulator="EMU_MPS", runs=shots, cache=cfg.cache, jobs_log=cfg.jobs_log,
                         deadline_s=cfg.deadline_s, poll_s=cfg.poll_s)
        cached = cfg.cache.get(cloud.key(unweighted)) is not None
        engine, weights_used, note = choose_engine(atoms, weighted, backend, cfg.make_client is not None,
                                                   cap.used() < cap.max_jobs, cached, max_jobs=cap.max_jobs,
                                                   spacing_um=min_spacing(emb), emu=emu,
                                                   degree=2 * len(problem.edges) / atoms)
        chosen = BACKEND_OF[engine]
        reserved = chosen == "cloud" and not cached
        if reserved:  # also when a close register falls back to the cloud (SLOW_NOTE)
            with self._lock:
                busy = any(turn == self.turn and self._jobs[j]["state"] in ("queued", "running")
                           for j, turn in self._cloud_turn.items())
            if busy:
                raise ToolError(CLOUD_BUSY)
            if not self.published():
                raise ToolError(CLOUD_FIRST)
        if reserved and not cap.reserve():  # another session took the last run
            raise ToolError((EMU_CAP_REACHED if emu else CAP_REACHED).format(max=cap.max_jobs))
        seq = build_sequence(emb, problem.weights) if weights_used else unweighted

        statements = [WEIGHTED_LOCAL if weights_used else WEIGHTED_AFTER if weighted else UNWEIGHTED]
        if emb.mismatches:
            statements.append(EMBEDDED.format(n=emb.mismatches))
        approximate = engine == "emu-mps"
        expected_s = list(EMU_SPARSE_EXPECTED_S if approximate and atoms > EMU_MAX_ATOMS else EXPECTED_S[engine])
        if approximate:
            statements.append(APPROXIMATE)
        facts = {"weights_in_problem": weighted, "weights_used_in_quantum_run": weights_used,
                 "weights_need_local_detuning": weighted, "embedding": emb.method, "mismatches": emb.mismatches,
                 "fresnel_check": fresnel_check(emb), "statements": statements}
        with self._lock:
            self._count += 1
            while (self.ws.root / "quantum" / f"q{self._count}.json").exists():  # left by an earlier server
                self._count += 1
            job_id = f"q{self._count}"
            self._jobs[job_id] = {"job_id": job_id, "state": "queued", "backend": chosen, "emulator": engine,
                                  "approximate": approximate, "settings": EMU_SETTINGS.get(engine), "atoms": atoms,
                                  "shots": shots, "weights_used": weights_used, "elapsed_s": 0.0,
                                  "running_s": 0.0, "expected_s": expected_s, "replayed": False, "waiting": False}
            self._started[job_id] = time.monotonic()
            self._done[job_id] = threading.Event()
            if reserved:
                self._cloud_turn[job_id] = self.turn
        self._emit(job_id)
        slow_s = 3 * expected_s[1]  # a local run this far past the range its card shows is stopped
        if engine == "EMU_MPS":
            emulator = cloud
        elif engine == "QuTiP exact":
            emulator = LocalEmulator(shots, cfg.cache, timeout_s=min(slow_s, placement.LOCAL_TIMEOUT_S))
        else:
            emulator = PasqalEmulator(engine, shots, cfg.cache, cfg.emu_python,
                                      timeout_s=min(slow_s, placement.EMU_TIMEOUT_S))
        thread = threading.Thread(target=self._run, name=f"quantum-{job_id}", daemon=True,
                                  args=(job_id, problem, emb, seq, emulator, facts, reserved, weights_used))
        with self._lock:
            self._threads.append(thread)
        thread.start()
        return {"job_id": job_id, "backend": chosen, "emulator": engine, "approximate": approximate, "atoms": atoms,
                "shots": shots, "weights_used": weights_used, "expected_s": expected_s, "note": note}

    def _emit(self, job_id: str, **changes) -> None:
        with self._lock:
            self._jobs[job_id].update(changes)
            self._clock(job_id)
            snapshot = json.loads(json.dumps(self._jobs[job_id]))
        self.emit(AgentEvent("quantum.job", time.time(), ORCHESTRATOR, snapshot))

    def _clock(self, job_id: str) -> None:
        """Brings the job's times up to now: elapsed_s since it started, running_s since it first ran (0 until then).
        The caller holds the lock."""
        now, data = time.monotonic(), self._jobs[job_id]
        if data["state"] == "running":
            self._running.setdefault(job_id, now)
        data["elapsed_s"] = round(now - self._started[job_id], 1)
        data["running_s"] = round(now - self._running[job_id], 1) if job_id in self._running else 0.0

    def _run(self, job_id, problem, emb, seq, emulator, facts, reserved, weights_used) -> None:
        t0 = time.monotonic()
        held = [reserved]

        def release():
            if held[0]:
                held[0] = False
                self.config.cap.release()

        def on_status(status: str, elapsed: float) -> None:
            release()  # a cloud batch is in the jobs log by the time it reports a status
            if status == "WAITING":  # the site-wide local slot is taken; by another session unless this one runs
                with self._lock:
                    own = any(j != job_id and d["backend"] == "local" and d["state"] == "running"
                              for j, d in self._jobs.items())
                if not own:
                    self._emit(job_id, state="queued", waiting=True)
                return
            state = {"PENDING": "queued", "RUNNING": "running"}.get(status)
            if state and state != self._jobs[job_id]["state"]:
                self._emit(job_id, state=state, waiting=False)

        try:
            if isinstance(emulator, Emulator) and reserved:
                try:
                    emulator.client = self.config.make_client()
                except Exception:
                    raise _Plain(CLOUD_OFF) from None
            res = emulator.run(seq, on_status, self._stop)
            inst = instance_of(problem)
            best = best_sample(inst, emb.qubit_ids, res.counts)
            rows = repaired_sets(inst, emb.qubit_ids, res.counts, None)
            top = next(r for r in rows if r["nodes"] == sorted(best.nodes))
            control = random_control(inst, emb.qubit_ids, res.counts)
            counts = dict(sorted(res.counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_COUNTS])
            job = self._jobs[job_id]
            settings = emulator.settings if isinstance(emulator, LocalEmulator) else job["settings"]
            result = {
                "job_id": job_id, "backend": job["backend"], "emulator": job["emulator"],
                "approximate": job["approximate"], "settings": settings,
                "atoms": len(emb.qubit_ids), "shots": emulator.runs, "qubit_ids": emb.qubit_ids,
                "counts": counts,
                "samples": rows[:TOP_SAMPLES],
                "best": {**top, "feasible_shots": best.feasible_shots, "total_shots": best.total_shots},
                "random_control": control,
                "facts": facts,
                "timings": {"queued_s": res.queued_s, "ran_s": res.ran_s, "seconds": round(time.monotonic() - t0, 3)},
                "replayed": res.replayed,
                "batch_id": res.batch_id,
            }
            try:  # the record only draws the run for the person; a fault in it must not fail the run
                result["record"] = run_record(problem, emb, inst, weights_used, counts, best, control)
            except Exception:
                traceback.print_exc(file=sys.stderr)
            self._write(job_id, result)
            self._emit(job_id, state="done", replayed=res.replayed, facts=facts, settings=settings,
                       result={"path": f"/workspace/quantum/{job_id}.json", "best_nodes": result["best"]["nodes"],
                               "best_weight": best.weight})
        except Exception as e:
            if isinstance(e, _Plain):
                error = str(e)
            else:
                traceback.print_exc(file=sys.stderr)
                error = str(e) if isinstance(e, (RuntimeError, TimeoutError)) and str(e) else (
                    "The quantum run failed unexpectedly.")
            self._emit(job_id, state="failed", error=error, facts=facts)
        finally:
            release()
            self._done[job_id].set()

    def _write(self, job_id: str, result: dict) -> None:
        folder = self.ws.root / "quantum"
        if not stat.S_ISDIR(os.lstat(folder).st_mode):  # never write through a planted symlink
            raise RuntimeError("The quantum results folder is not a real folder.")
        fd = os.open(folder / f"{job_id}.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w") as f:
            json.dump(result, f, indent=1)

    def _known(self, job_id: str) -> None:
        if job_id not in self._jobs:
            raise ToolError(f"There is no quantum job {job_id}; job ids look like q1.")

    def status(self, job_id: str) -> dict:
        self._known(job_id)
        if not self._done[job_id].is_set():
            with self._lock:
                self._clock(job_id)
        with self._lock:
            return json.loads(json.dumps(self._jobs[job_id]))

    def done(self, job_id: str) -> threading.Event:
        self._known(job_id)
        return self._done[job_id]

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            threads = list(self._threads)
        for t in threads:
            t.join(15)


def record_view(result: dict) -> dict | None:
    """The part of a result file the person's record of the run is drawn from, or None when it has no record."""
    if not isinstance(result, dict) or "record" not in result:
        return None
    return {k: result.get(k) for k in RECORD_VIEW}


_FORMAT = ('{"name": "...", "objective": "...", "nodes": [{"id": "...", "label": "...", "weight": 2.5, "x": 0, "y": 0} '
           'or with "lat" and "lon" instead of "x" and "y"], "conflict": {"kind": "distance", "radius": 1.5} or '
           '{"kind": "edges", "edges": [["id1", "id2"], ...]}, "weight_label": "weekly pallets"}')

SCHEMAS = {
    "run_quantum": _schema({
        "problem_path": {"type": "string", "description": "The problem file, such as /workspace/work/problem.json."},
        "backend": {"type": "string", "enum": list(BACKENDS),
                    "description": f"auto (the default) runs the problem on this server, on Pasqal's emu-sv up to "
                                   f"{EMU_SV_MAX_ATOMS} atoms or emu-mps up to {EMU_MAX_ATOMS} ({EMU_SPARSE_MAX_ATOMS} "
                                   "when the conflicts are sparse), and an unweighted problem of "
                                   f"{EMU_SPARSE_MAX_ATOMS + 1} to {CLOUD_MAX_ATOMS} atoms on Pasqal's cloud emulator. "
                                   "Choose cloud only when the person asks for a run on Pasqal's cloud."},
        "shots": {"type": "integer", "minimum": 100, "maximum": 1000,
                  "description": f"How many samples to take; {DEFAULT_SHOTS} by default."}},
        ["problem_path"]),
    "quantum_status": _schema({
        "job_id": {"type": "string", "description": "The job id run_quantum returned, such as q1."},
        "wait_s": {"type": "integer", "minimum": 0,
                   "description": "Wait up to this many seconds for the job to finish before answering; 0 answers "
                                  "at once, and longer waits are cut to 90 seconds."}},
        ["job_id"]),
}

DESCRIPTIONS = {
    "run_quantum": (
        "Run a selection problem with conflicts (choose the best set of items where some pairs exclude each other, "
        "a maximum independent set, weighted or not) on a neutral-atom emulator. First write the problem as JSON "
        f"under /workspace/work in this form: {_FORMAT}. label and weight are optional. weight_label is optional: a "
        "short name for what the weights measure, such as \"weekly pallets\", used to label the weights in the "
        "person's record of the run. With a distance conflict, two "
        "nodes conflict when they are closer than the radius, and every node needs x and y (the radius in the same "
        "unit) or lat and lon (the radius in kilometres). With an edges conflict, list each conflicting pair. "
        f"Atoms closer than {EMU_MIN_UM:g} µm are refused, because Pasqal's emulators do not handle them reliably; "
        "the edges form, which lists the conflict pairs, may place such a problem when its conflicts are sparse, "
        "and refuses it when placing it would lose too many of its conflict pairs. "
        "Weights are positive numbers, on every node or on none. The file may hold up to "
        f"{MAX_NODES} nodes, but each node is one atom. Pasqal's emulators on this server take up to {EMU_MAX_ATOMS} "
        f"atoms: emu-sv, an exact simulation, up to {EMU_SV_MAX_ATOMS} atoms, and emu-mps, which approximates the "
        f"quantum state, from {EMU_SV_MAX_ATOMS + 1} to {EMU_MAX_ATOMS}, so its results are approximate. emu-mps also "
        f"takes {EMU_MAX_ATOMS + 1} to {EMU_SPARSE_MAX_ATOMS} atoms when the conflicts are sparse, meaning each item "
        f"conflicts with at most {EMU_SPARSE_MAX_DEGREE} others on average (twice the number of conflict pairs "
        "divided by the number of items); a denser problem of that size is too crowded to emulate here in reasonable "
        "time, so it is refused and the classical answer stands. Both apply "
        "weights through local detuning, which no current Pasqal QPU offers. Pasqal's cloud emulator (EMU_MPS) takes "
        f"up to {CLOUD_MAX_ATOMS} atoms without weights; use backend cloud only when the person asks for a run on "
        f"Pasqal's cloud or the problem is unweighted and has {EMU_SPARSE_MAX_ATOMS + 1} to {CLOUD_MAX_ATOMS} atoms. "
        f"A weighted problem over {EMU_SPARSE_MAX_ATOMS} atoms is not run on an emulator. {SPLIT_NOT_YET} Without Pasqal's emulators "
        f"the server falls back to an exact emulation of up to {LOCAL_MAX_ATOMS} atoms, which atoms sitting very close "
        "together make slow: such a "
        "problem goes to the cloud emulator when it has no weights, and with weights it is refused, but a copy of the "
        "file without the weights can still run, with the weights applied to its samples afterwards. The result "
        "file's emulator field names the engine that ran. backend cloud on a weighted "
        "problem samples it without weights and applies them afterwards on a classical computer. The call returns at "
        "once with a job id; follow it with quantum_status. When the job is done, /workspace/quantum/<job_id>.json "
        "holds the counts, the most frequent decoded sets (each with raw_count, the shots measured as that set, and "
        "repaired_count, the shots that became it only after conflicting items were dropped), the best set, a random "
        "baseline and facts. Repeat the "
        "facts' statements to the person as they are written."),
    "quantum_status": (
        "Report a quantum job's state (queued, running, done or failed), waiting up to wait_s seconds for it to "
        "finish; waits are cut to 90 seconds. When it is done, read /workspace/quantum/<job_id>.json for the results."),
}
