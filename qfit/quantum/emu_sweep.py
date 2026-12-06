"""Measure where Pasqal's emulators converge and how long they take on this server.

    python -m qfit.quantum.emu_sweep --python ~/.local/share/qfit/emu-venv/bin/python

Runs emu-sv and emu-mps over dense synthetic registers and the problem files earlier sessions in runs/ passed to
run_quantum, one run at a time, pausing while a live session or another emulator run is on the machine. After every run
it rewrites the results file, so a stopped sweep resumes where it left off when started again with the same --out.
"""
import argparse
import json
import math
import os
import random
import subprocess
import sys
import time
from math import cos, dist, sin
from pathlib import Path

from qfit.agent.quantum_runs import EMU_SPARSE_MAX_ATOMS, EMU_SV_MAX_ATOMS
from qfit.quantum.placement import (EMU_SETTINGS, LOW_MEMORY, Embedding, PasqalEmulator, build_sequence,
                                    embed_problem, min_spacing, parse_problem, retry_dt)
from qfit.quantum.register import EmbeddingError

SPACINGS = (4.5, 4.25, 4.0, 3.75, 3.5, 3.25, 3.0)
SHOTS = 500
RUN_TIMEOUT_S = 420
SLOW_S = 360  # a run over six minutes counts as too slow for its size
MARGIN_UM = 0.25
ADAPTIVE_FROM_UM = 4.0
BUDGET_S = 14400
LOW_MEMORY_WAIT_S = 1800
RESULTS = Path(__file__).with_name("emu_sweep_results.json")
PRODUCTION_DT = {engine: settings["dt"] for engine, settings in EMU_SETTINGS.items()}
MAX_LOAD = 4.5  # a 1-minute load average above this after a run means something else shared the machine
POLL_S = 30
FOREIGN = ("[e]mu_runner.py", "[q]fit.quantum.placement sample")  # bracketed so no shell matches its own command
OUT_OF_TIME = "The time budget was used up."
UNMEASURED = ("not run", "low memory")  # runs that never happened; a resumed sweep tries them again
KEPT = ("edges", "emu_mps_sparse")  # written by hand from the results, kept when the sweep runs again
RECORD = ("phase", "case", "engine", "atoms", "weighted", "min_um", "dt")


def layout(n: int, spacing_um: float, seed: int) -> dict[str, tuple[float, float]]:
    """n atoms thrown at random into the smallest disc that takes them at least spacing_um apart, then one more atom
    exactly spacing_um from one of them, so the register is dense and its closest pair is exactly spacing_um."""
    rng = random.Random(seed)
    radius = spacing_um * math.sqrt(n * math.sqrt(3) / (2 * math.pi))  # hexagonal packing, the densest there is
    points: list[tuple[float, float]] = []
    misses = 0
    while len(points) < n - 1:
        r, a = radius * math.sqrt(rng.random()), rng.uniform(0, 2 * math.pi)
        p = (r * cos(a), r * sin(a))
        if all(dist(p, q) >= spacing_um for q in points):
            points.append(p)
            misses = 0
        else:
            misses += 1
            if misses == 2000:
                radius *= 1.05
                misses = 0
    while True:
        q, a = rng.choice(points), rng.uniform(0, 2 * math.pi)
        p = (q[0] + spacing_um * cos(a), q[1] + spacing_um * sin(a))
        if all(dist(p, o) >= spacing_um for o in points if o is not q):
            points.append(p)
            return {f"a{i}": xy for i, xy in enumerate(points)}


def campaign_problems(root: Path = Path("runs")) -> list[tuple[str, Path]]:
    """Each existing problem file the campaign's sessions passed to run_quantum, once, as ("<sid>/<file>", path)."""
    found: dict[Path, str] = {}
    for events in sorted(root.glob("*/events.jsonl")):
        for line in events.read_text().splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            data = event.get("data") or {}
            if event.get("type") != "tool.started" or data.get("name") != "run_quantum":
                continue
            given = (data.get("input") or {}).get("problem_path")
            if not isinstance(given, str) or not given.startswith("/workspace/"):
                continue
            path = events.parent / "workspace" / given.removeprefix("/workspace/")
            if path.is_file():
                found.setdefault(path, f"{events.parent.name}/{path.name}")
    return [(case, path) for path, case in found.items()]


def identity(r: dict) -> tuple:
    return r["phase"], r["case"], r["engine"], r["dt"], r["weighted"]


def summarise(runs: list[dict], finished: bool = True) -> dict:
    """The floor, size limits, time ranges and blocking sentence the runs support. Only measured runs count: a spacing
    or size without a clean run never passes, and a sweep that has not finished, ran out of time or was refused for
    low memory is blocked. Raises ValueError when an engine has no spacing in SPACINGS that rests on clean runs."""
    unfinished = not finished or any(r["error"] == "low memory" or r["detail"] == OUT_OF_TIME
                                     for r in runs if not r["contended"])
    runs = [r for r in runs if not r["contended"] and r["error"] not in UNMEASURED]

    def of(engine: str) -> list[dict]:
        return [r for r in runs if r["engine"] == engine]

    def floor(engine: str) -> float:
        failed = [r["min_um"] for r in of(engine) if r["phase"] in ("floor", "retry", "real")
                  and r["dt"] == PRODUCTION_DT[engine] and r["error"] == "converge"]
        clean = {r["min_um"] for r in of(engine) if r["phase"] == "floor" and r["dt"] == PRODUCTION_DT[engine]
                 and r["error"] is None}
        holding = None
        for s in SPACINGS:  # from the largest down, each one measured clean and with no convergence error from it up
            if s not in clean or any(m >= s for m in failed):
                break
            holding = s
        if holding is None and failed and max(failed) >= SPACINGS[0]:
            raise ValueError(f"{engine} did not converge at {max(failed)} µm, so its floor is above "
                             f"{SPACINGS[0]} µm.")
        if holding is None:
            raise ValueError(f"{engine} has no clean floor run at {SPACINGS[0]} µm, so its floor is not measured.")
        return holding

    floor_sv, floor_mps = floor("emu-sv"), floor("emu-mps")
    raw = max(floor_sv, floor_mps)
    if raw + MARGIN_UM <= ADAPTIVE_FROM_UM:
        emu_min, adaptive = raw + MARGIN_UM, {"needed": False, "reliable_um": None, "retries_ok": None}
    else:
        retries = [r for r in runs if r["phase"] == "retry"]
        emu_min = ADAPTIVE_FROM_UM
        adaptive = {"needed": True, "reliable_um": raw + MARGIN_UM,
                    "retries_ok": all(r["error"] is None for r in retries) if retries else None}

    # An emu-sv convergence error that the smaller step rescued counts as a success taking both runs' time, as in
    # production, where the retry follows the failed run.
    rescued = {(r["case"], r["weighted"]): r["seconds"] for r in runs if r["phase"] == "retry" and r["error"] is None}

    def effective(r: dict) -> dict:
        key = (r["case"], r["weighted"])
        if r["engine"] == "emu-sv" and r["error"] == "converge" and key in rescued:
            return {**r, "error": None, "seconds": (r["seconds"] or 0) + rescued[key]}
        return r

    timed = [effective(r) for r in runs if r["phase"] != "retry" and r["min_um"] >= emu_min]

    def max_atoms(engine: str, sizes: tuple[int, ...], cap: int) -> int:
        placed = [r for r in timed if r["engine"] == engine]
        best = 0
        for n in sizes:  # each size needs a clean run of its own at the floor, and nothing up to it may fail
            if n > cap or not any(r["atoms"] == n and r["min_um"] == emu_min and r["error"] is None for r in placed) \
                    or not all(r["error"] in (None, "timeout") and (RUN_TIMEOUT_S if r["error"] else r["seconds"])
                               <= SLOW_S for r in placed if r["atoms"] <= n):
                break
            best = n
        return best

    def expected(engine: str, limit: int) -> list[int] | None:
        times = [r["seconds"] for r in timed if r["engine"] == engine and r["error"] is None and r["atoms"] <= limit]
        if not times:
            return None
        return [max(5, 5 * math.floor(min(times) / 5)), max(60, 30 * math.ceil(1.25 * max(times) / 30))]

    sv = max_atoms("emu-sv", (12, 14, 16), EMU_SV_MAX_ATOMS)
    mps = max_atoms("emu-mps", (20, 25, 30), EMU_SPARSE_MAX_ATOMS)
    if unfinished:
        blocked = "The sweep did not finish, so some cases were not measured."
    elif floor_mps + MARGIN_UM > ADAPTIVE_FROM_UM:
        blocked = (f"emu-mps needs more than {ADAPTIVE_FROM_UM} µm once the {MARGIN_UM} µm margin is added, and the "
                   "smaller step only helps emu-sv.")
    elif adaptive["retries_ok"] is False:
        blocked = "The smaller step did not rescue every emu-sv run."
    elif sv == 0:
        blocked = "emu-sv is too slow even at 12 atoms."
    elif mps == 0:
        blocked = "emu-mps is too slow even at 20 atoms."
    elif mps < 30:
        blocked = "The downlink sample needs 30 atoms on emu-mps."
    else:
        blocked = None
    return {"emu_min_um": emu_min, "raw_floor_um": raw, "emu_sv_max_atoms": sv, "emu_max_atoms": mps,
            "expected_s": {"emu-sv": expected("emu-sv", sv), "emu-mps": expected("emu-mps", mps)},
            "adaptive_dt": adaptive, "blocked": blocked}


def _record(spec: dict, seconds: float | None, error: str | None, detail: str | None, contended: bool = False) -> dict:
    return {**{k: spec[k] for k in RECORD}, "seconds": seconds, "error": error, "detail": detail,
            "contended": contended}


def _synthetic(phase: str, engine: str, n: int, s: float, weighted: bool, dt: int | None = None) -> dict:
    coords = layout(n, s, 0)
    rng = random.Random(0)
    return {"phase": phase, "case": f"layout-{n}-{s}-0", "engine": engine, "atoms": n, "weighted": weighted,
            "min_um": s, "dt": dt or PRODUCTION_DT[engine],
            "embedding": Embedding(list(coords), coords, "geometric", []),
            "weights": {i: rng.uniform(1, 10) for i in coords} if weighted else None}


def _real(case: str, path: Path) -> tuple[dict, str | None]:
    """The run for a campaign problem, and None; or the fields known so far and why it is not run."""
    spec = {"phase": "real", "case": case, "engine": "emu-sv", "atoms": 0, "weighted": False, "min_um": None,
            "dt": PRODUCTION_DT["emu-sv"]}
    try:
        problem = parse_problem(json.loads(path.read_text()))
    except (OSError, ValueError) as e:
        return spec, f"It is not a valid problem file: {e}"
    atoms = len(problem.ids)
    engine = "emu-sv" if atoms <= EMU_SV_MAX_ATOMS else "emu-mps"
    spec.update(engine=engine, atoms=atoms, weighted=problem.weights is not None, dt=PRODUCTION_DT[engine])
    if atoms > EMU_SPARSE_MAX_ATOMS:
        return spec, f"It has {atoms} nodes, more than {EMU_SPARSE_MAX_ATOMS}."
    if atoms < 2:
        return spec, "It has a single node."
    try:
        emb = embed_problem(problem)
    except (EmbeddingError, ValueError) as e:
        return spec, f"It could not be placed: {e}"
    spec["min_um"] = round(min_spacing(emb), 6)
    if spec["min_um"] < SPACINGS[-1]:
        return spec, f"Its closest pair is {spec['min_um']:.2f} µm, under {SPACINGS[-1]} µm."
    return {**spec, "embedding": emb, "weights": problem.weights}, None


def measure(spec: dict, python: str) -> dict:
    """One run of spec on Pasqal's emulator, waiting out a low-memory refusal for up to LOW_MEMORY_WAIT_S."""
    emulator = PasqalEmulator(spec["engine"], SHOTS, None, python)  # no cache, so nothing replays into real sessions
    emulator.settings = {**EMU_SETTINGS[spec["engine"]], "dt": spec["dt"]}
    emulator.timeout_s = RUN_TIMEOUT_S
    seq = build_sequence(spec["embedding"], spec["weights"])
    waited = 0
    while True:
        t0 = time.monotonic()
        try:
            emulator.run(seq)
            return _record(spec, round(time.monotonic() - t0, 1), None, None)
        except TimeoutError as e:
            return _record(spec, None, "timeout", str(e))
        except Exception as e:  # the emulator reports every failure as a sentence
            if str(e) != LOW_MEMORY:
                error = "converge" if "did not converge" in str(e) else "other"
                return _record(spec, round(time.monotonic() - t0, 1), error, str(e))
            if waited >= LOW_MEMORY_WAIT_S:
                return _record(spec, None, "low memory", str(e))
            time.sleep(60)
            waited += 60


def _busy() -> bool:
    """A live session's container or another emulator run is on the machine."""
    sessions = subprocess.run(["docker", "ps", "-q", "--filter", "name=qfit-ws-"], capture_output=True,
                              text=True, check=True).stdout.strip()
    return bool(sessions) or any(subprocess.run(["pgrep", "-f", p], capture_output=True).returncode == 0
                                 for p in FOREIGN)


def _contended() -> bool:
    return _busy() or os.getloadavg()[0] > MAX_LOAD


class Sweep:
    def __init__(self, python: str, out: Path, budget_s: float):
        old = json.loads(out.read_text()) if out.exists() else {}
        self.python, self.out, self.budget_s = python, out, budget_s
        self.runs = [r for r in old.get("runs", []) if r["error"] not in UNMEASURED]
        self.before_s = old.get("wall_s", 0.0)
        self.start, self.waited = time.monotonic(), 0.0

    def spent(self) -> float:
        """Seconds counted against the budget, over every start of this sweep; waiting for the machine is not."""
        return self.before_s + time.monotonic() - self.start - self.waited

    def add(self, record: dict) -> dict:
        self.runs.append(record)
        self.write()
        return record

    def run(self, spec: dict) -> dict:
        """The record for spec: the one already measured, or a new one, repeated once if the machine was busy."""
        same = [r for r in self.runs if identity(r) == identity(spec)]
        clean = [r for r in same if not r["contended"]]
        if clean or len(same) >= 2:
            return (clean or same)[-1]
        record = same[-1] if same else None
        for _ in range(2 - len(same)):
            if self.spent() > self.budget_s:
                return self.add(_record(spec, None, "not run", OUT_OF_TIME))
            t0 = time.monotonic()
            while _busy():
                time.sleep(POLL_S)
            self.waited += time.monotonic() - t0
            record = measure(spec, self.python)
            record["contended"] = _contended()
            self.add(record)
            if not record["contended"]:
                break
        return record

    def write(self, finished: bool = False) -> None:
        try:
            summary = summarise(self.runs, finished)
        except ValueError as e:
            summary = {"summary_error": str(e)}
        data = {**summary, "budget_s": self.budget_s, "wall_s": round(self.spent(), 1), "runs": self.runs}
        old = json.loads(self.out.read_text()) if self.out.exists() else {}
        data.update({key: old[key] for key in KEPT if key in old})
        tmp = self.out.with_name(self.out.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        os.replace(tmp, self.out)


def _retry_failures(sweep: Sweep) -> None:
    """When the smaller step is needed, run each emu-sv floor or size run that did not converge from
    ADAPTIVE_FROM_UM up again at retry_dt, as production would."""
    adaptive = summarise(sweep.runs)["adaptive_dt"]
    if not adaptive["needed"]:
        return
    failed = [r for r in sweep.runs if r["phase"] in ("floor", "size") and r["engine"] == "emu-sv"
              and r["dt"] == PRODUCTION_DT["emu-sv"] and not r["contended"] and r["error"] == "converge"
              and r["min_um"] >= ADAPTIVE_FROM_UM]
    for r in failed:
        if dt := retry_dt(r["min_um"], adaptive["reliable_um"]):
            sweep.run(_synthetic("retry", "emu-sv", r["atoms"], r["min_um"], r["weighted"], dt))


def _sizes(sweep: Sweep) -> bool:
    """The retry and size phases at the floor the runs so far give; False when they give no floor."""
    try:
        _retry_failures(sweep)
    except ValueError:
        return False
    s = summarise(sweep.runs)["emu_min_um"]
    for n in (12, 14):
        sweep.run(_synthetic("size", "emu-sv", n, s, True))
    for n in (25, 30):
        for weighted in (True, False):
            sweep.run(_synthetic("size", "emu-mps", n, s, weighted))
    _retry_failures(sweep)
    return True


def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="python -m qfit.quantum.emu_sweep", description=__doc__.split("\n\n")[0])
    ap.add_argument("--python", required=True, help="the Python of the emulator environment")
    ap.add_argument("--out", type=Path, default=RESULTS, help="the results file, resumed when it exists")
    ap.add_argument("--budget-s", type=float, default=BUDGET_S, help="seconds of running before no new run starts")
    ap.add_argument("--smoke", action="store_true", help="two quick runs at 4.5 µm, to check the set-up")
    args = ap.parse_args(argv)
    sweep = Sweep(args.python, args.out, args.budget_s)

    if args.smoke:
        for engine, n in (("emu-sv", 8), ("emu-mps", 17)):
            sweep.run(_synthetic("floor", engine, n, SPACINGS[0], True))
        return

    for engine, n in (("emu-sv", 16), ("emu-mps", 20)):
        for weighted in (True, False):
            misses = 0
            for s in SPACINGS:
                record = sweep.run(_synthetic("floor", engine, n, s, weighted))
                misses = misses + 1 if record["error"] == "converge" else 0
                if misses == 2:
                    break
    if not _sizes(sweep):
        sweep.write()
        return
    for case, path in campaign_problems():
        spec, reason = _real(case, path)
        if reason:
            sweep.add(_record(spec, None, "not run", reason))
        else:
            sweep.run(spec)
    _sizes(sweep)  # again, in case a campaign problem moved the floor; runs already measured are skipped
    sweep.write(finished=True)

if __name__ == "__main__":
    main(sys.argv[1:])
