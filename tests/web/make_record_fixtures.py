"""Quantum run records in the shape GET /api/sessions/{id}/quantum/{job_id} serves, for developing the record view.

record-depots.json and record-depots-unweighted.json are real runs: the depot sample through QuantumRuns and the local
exact emulator, with no cache, so this takes a minute or two. record-downlink.json is a drawing fixture, not a run: a
30-atom register needs the cloud emulator, so its 500 readings are drawn at random (random.Random(7), each atom excited
with probability 0.25) and scored through run_record, and its backend, emulator, timings and replayed fields are
written here to look like a cloud run; its batch_id is null, since no batch exists.
After generation, record-depots.json had its emulator, approximate and settings fields retold as an emu-sv run.
Usage: python tests/web/make_record_fixtures.py OUT_DIR
"""
import json
import random
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tests"), str(REPO / "tests" / "web")]
from sample_problems import conflict_edges  # noqa: E402

from qfit.agent.quantum_runs import (EMULATORS, TOP_COUNTS, JobCap, QuantumConfig, QuantumRuns,  # noqa: E402
                                          record_view)
from qfit.quantum.decode import best_sample, random_control  # noqa: E402
from qfit.quantum.emulator import CountsCache  # noqa: E402
from qfit.quantum.placement import (EMBEDDED, UNWEIGHTED, embed_problem, instance_of, parse_problem,  # noqa: E402
                                       run_record)
from qfit.quantum.register import fresnel_check  # noqa: E402

OLD = REPO / "tests" / "fixtures" / "old-samples"  # the earlier samples these records were made from


class HostWorkspace:
    """The host side of a workspace: problem and result files only, no container."""

    def __init__(self, root: Path):
        self.root = root
        for area in ("work", "quantum"):
            (root / area).mkdir(parents=True, exist_ok=True)


def depots(weighted: bool) -> dict:
    towns = pd.read_csv(OLD / "depots-candidate-towns-12.csv")
    nodes = [{"id": t.town, "label": t.town, "lat": t.lat, "lon": t.lon} for t in towns.itertuples()]
    if weighted:
        for n, t in zip(nodes, towns.itertuples()):
            n["weight"] = float(t.weekly_pallets)
    return {"name": "Midlands depots", "objective": "Serve the most weekly pallets", "nodes": nodes,
            "conflict": {"kind": "distance", "radius": 40}, **({"weight_label": "weekly pallets"} if weighted else {})}


def run(problem: dict) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log = tmp / "jobs.jsonl"
        runs = QuantumRuns(HostWorkspace(tmp / "ws"), QuantumConfig(CountsCache(tmp / "counts.jsonl"), log,
                                                                    JobCap(log, 0), None), lambda event: None)
        (runs.ws.root / "work" / "problem.json").write_text(json.dumps(problem))
        job_id = runs.start("/workspace/work/problem.json", backend="local")["job_id"]
        runs.done(job_id).wait()
        status = runs.status(job_id)
        if status["state"] != "done":
            sys.exit(f"The run failed: {status.get('error')}")
        return record_view(json.loads((runs.ws.root / "quantum" / f"{job_id}.json").read_text()))


def downlink() -> dict:
    passes = pd.read_csv(OLD / "downlink-passes-30.csv", parse_dates=["start_utc", "end_utc"])
    p = parse_problem({"name": "Downlink passes", "objective": "Book the most passes",
                       "nodes": [{"id": pass_id} for pass_id in passes.pass_id],
                       "conflict": {"kind": "edges", "edges": conflict_edges(passes)}})
    emb = embed_problem(p)
    rng = random.Random(7)
    counts: dict[str, int] = {}
    for _ in range(500):
        bits = "".join("1" if rng.random() < 0.25 else "0" for _ in emb.qubit_ids)
        counts[bits] = counts.get(bits, 0) + 1
    inst = instance_of(p)
    best = best_sample(inst, emb.qubit_ids, counts)
    control = random_control(inst, emb.qubit_ids, counts)
    top = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_COUNTS])
    facts = {"weights_in_problem": False, "weights_used_in_quantum_run": False, "weights_need_local_detuning": False,
             "embedding": emb.method, "mismatches": emb.mismatches, "fresnel_check": fresnel_check(emb),
             "statements": [UNWEIGHTED] + ([EMBEDDED.format(n=emb.mismatches)] if emb.mismatches else [])}
    return {"job_id": "q1", "backend": "cloud", "emulator": EMULATORS["cloud"], "batch_id": None,
            "atoms": len(emb.qubit_ids),
            "shots": 500, "timings": {"queued_s": 41.0, "ran_s": 128.0, "seconds": 172.4}, "replayed": False,
            "facts": facts, "record": run_record(p, emb, inst, False, top, best, control)}


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, view in (("record-depots.json", run(depots(True))), ("record-depots-unweighted.json", run(depots(False))),
                       ("record-downlink.json", downlink())):
        (out / name).write_text(json.dumps(view, indent=1, ensure_ascii=False) + "\n")
        print(f"wrote {out / name}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python tests/web/make_record_fixtures.py OUT_DIR")
    main(Path(sys.argv[1]))
