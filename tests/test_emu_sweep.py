import json
from itertools import combinations
from math import dist

import pytest

from qfit.quantum import emu_sweep
from qfit.quantum.emu_sweep import campaign_problems, layout, summarise
from qfit.quantum.placement import retry_dt


def run(engine, min_um, error=None, seconds=30.0, atoms=None, phase="floor", dt=None, contended=False):
    atoms = atoms or (16 if engine == "emu-sv" else 20)
    return {"phase": phase, "case": f"layout-{atoms}-{min_um}-0", "engine": engine, "atoms": atoms,
            "weighted": True, "min_um": min_um, "dt": dt or (10 if engine == "emu-sv" else 20),
            "seconds": None if error in ("timeout", "low memory", "not run") else seconds, "error": error,
            "detail": None, "contended": contended}


def clean_down_to(engine, lowest):
    return [run(engine, s) for s in emu_sweep.SPACINGS if s >= lowest]


def complete(floor=3.0, mps_floor=3.0):
    """A finished sweep: clean floor runs down to each engine's floor, a convergence error below it, and clean size
    runs at the floor plus the margin."""
    at = max(floor, mps_floor) + emu_sweep.MARGIN_UM
    runs = clean_down_to("emu-sv", floor) + clean_down_to("emu-mps", mps_floor)
    runs += [run("emu-sv", floor - 0.25, "converge")] if floor > 3.0 else []
    runs += [run("emu-mps", mps_floor - 0.25, "converge")] if mps_floor > 3.0 else []
    return runs + [run("emu-sv", at, atoms=n, phase="size") for n in (12, 14)] + \
        [run("emu-mps", at, atoms=n, phase="size") for n in (25, 30)]


def test_layout_is_dense_with_one_exact_pair():
    for n in (16, 30):
        for seed in range(3):
            coords = layout(n, 3.75, seed)
            assert sorted(coords) == sorted(f"a{i}" for i in range(n))
            distances = [dist(a, b) for a, b in combinations(coords.values(), 2)]
            assert min(distances) == pytest.approx(3.75, abs=1e-9)
            assert all(d >= 3.75 - 1e-9 for d in distances)
            assert layout(n, 3.75, seed) == coords


def test_retry_dt():
    assert retry_dt(4.0, 4.25) == 6
    assert retry_dt(2.0, 4.25) == 1
    assert retry_dt(4.25, 4.25) is None


def test_summarise_rules():
    # (a) the floor is the larger of the two engines' floors, plus the margin
    a = summarise(complete(3.5))
    assert (a["raw_floor_um"], a["emu_min_um"]) == (3.5, 3.75)
    assert (a["emu_sv_max_atoms"], a["emu_max_atoms"]) == (16, 30)
    assert a["adaptive_dt"] == {"needed": False, "reliable_um": None, "retries_ok": None}
    assert a["blocked"] is None

    # (b) a timeout never moves the floor, but it does limit the size
    b = summarise(complete() + [run("emu-sv", 3.25, "timeout")])
    assert b["raw_floor_um"] == 3.0 and b["emu_sv_max_atoms"] == 14

    # (c) a slow run limits the size; 30 atoms on emu-mps is needed for the downlink sample
    c = summarise(complete(3.5) + [run("emu-sv", 3.75, seconds=400.0), run("emu-mps", 3.75, seconds=400.0, atoms=30)])
    assert c["emu_sv_max_atoms"] == 14 and c["emu_max_atoms"] == 25
    assert c["blocked"] == "The downlink sample needs 30 atoms on emu-mps."

    # (d) the range a job card states, from the clean runs
    d = summarise(complete() + [run("emu-sv", 4.5, seconds=s, atoms=12) for s in (12.0, 40.0, 70.0)])
    assert d["expected_s"]["emu-sv"] == [10, 90]

    # (e) a floor above 4.0 µm with the margin needs the smaller step
    e = summarise([run("emu-sv", 3.75, "converge")] + clean_down_to("emu-sv", 4.0) + clean_down_to("emu-mps", 3.0))
    assert (e["raw_floor_um"], e["emu_min_um"]) == (4.0, 4.0)
    assert e["adaptive_dt"] == {"needed": True, "reliable_um": 4.25, "retries_ok": None}

    # (f) no spacing holds
    with pytest.raises(ValueError, match="emu-sv"):
        summarise(complete() + [run("emu-sv", 4.6, "converge", phase="real")])

    # (g) the smaller step does not help emu-mps
    g = summarise(complete(3.0, 4.0))
    assert g["blocked"] == ("emu-mps needs more than 4.0 µm once the 0.25 µm margin is added, and the smaller step "
                            "only helps emu-sv.")

    # (h) contended runs are ignored
    h = summarise(complete() + [run("emu-sv", 4.5, "converge", contended=True)])
    assert h["raw_floor_um"] == 3.0 and h["blocked"] is None


def test_partial_results_never_give_a_clean_summary():
    with pytest.raises(ValueError, match="emu-mps"):  # no emu-mps run yet
        summarise(clean_down_to("emu-sv", 3.0))
    # a spacing that was never measured clean is not a floor
    gap = [r for r in complete() if not (r["engine"] == "emu-sv" and r["min_um"] == 3.75)]
    assert summarise(gap)["raw_floor_um"] == 4.0
    # a size with no run of its own does not pass
    no30 = summarise([r for r in complete() if r["atoms"] != 30])
    assert no30["emu_max_atoms"] == 25 and no30["blocked"] is not None
    assert summarise([r for r in complete() if r["atoms"] != 12])["emu_sv_max_atoms"] == 0
    # out of time, or not finished yet
    unfinished = "The sweep did not finish, so some cases were not measured."
    out_of_time = {**run("emu-mps", 3.25, "not run", atoms=30, phase="size"), "detail": emu_sweep.OUT_OF_TIME}
    assert summarise(complete() + [out_of_time])["blocked"] == unfinished
    assert summarise(complete(), finished=False)["blocked"] == unfinished
    skipped = {**run("emu-sv", 2.0, "not run", phase="real"), "detail": "Its closest pair is 2.00 µm, under 3.0 µm."}
    assert summarise(complete() + [skipped])["blocked"] is None


def test_a_low_memory_record_is_ignored():
    s = summarise(complete() + [run("emu-sv", 3.25, "low memory")])
    assert s["emu_sv_max_atoms"] == 16 and s["expected_s"]["emu-sv"] == [30, 60]
    assert s["blocked"] == "The sweep did not finish, so some cases were not measured."


@pytest.fixture
def quiet_machine(monkeypatch):
    monkeypatch.setattr(emu_sweep, "_busy", lambda: False)
    monkeypatch.setattr(emu_sweep, "_contended", lambda: False)


def test_rerun_keeps_the_hand_written_blocks(tmp_path, monkeypatch, quiet_machine):
    out = tmp_path / "results.json"
    edges = {"max_lost": 2, "samples": [{"name": "downlink", "lost": 1}]}
    sparse = {"max_atoms": 30, "max_degree": 4}
    first = emu_sweep._record({"phase": "floor", "case": "layout-8-4.5-0", "engine": "emu-sv", "atoms": 8,
                               "weighted": True, "min_um": 4.5, "dt": 10}, 20.0, None, None)
    out.write_text(json.dumps({"edges": edges, "emu_mps_sparse": sparse, "runs": [first]}))
    calls = []
    monkeypatch.setattr(emu_sweep, "measure", lambda spec, python: calls.append(spec) or
                        emu_sweep._record(spec, 50.0, None, None))
    emu_sweep.main(["--python", "python", "--out", str(out), "--smoke"])
    data = json.loads(out.read_text())
    assert data["edges"] == edges and data["emu_mps_sparse"] == sparse
    assert [c["engine"] for c in calls] == ["emu-mps"]
    assert len(data["runs"]) == 2 and "raw_floor_um" in data


def test_campaign_problems(tmp_path):
    def session(sid, paths):
        work = tmp_path / sid / "workspace" / "work"
        work.mkdir(parents=True)
        events = [{"type": "tool.started", "data": {"name": "run_quantum", "input": {"problem_path": p}}}
                  for p in paths]
        events.append({"type": "tool.started", "data": {"name": "read_file", "input": {"path": "/workspace/x"}}})
        (tmp_path / sid / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
        return work

    one = session("s1", ["/workspace/work/p.json", "/workspace/work/p.json", "/workspace/work/gone.json"])
    (one / "p.json").write_text("{}")
    two = session("s2", ["/workspace/work/q.json"])
    (two / "q.json").write_text("{}")
    assert campaign_problems(tmp_path) == [("s1/p.json", one / "p.json"), ("s2/q.json", two / "q.json")]


def test_partial_file_survives_a_missing_floor(tmp_path, monkeypatch, quiet_machine):
    out = tmp_path / "results.json"
    calls = []

    def fake(spec, python):
        calls.append(spec)
        if spec["engine"] == "emu-sv":
            return emu_sweep._record(spec, 9.0, "converge", "exponentiation did not converge")
        return emu_sweep._record(spec, 9.0, None, None)

    monkeypatch.setattr(emu_sweep, "measure", fake)
    emu_sweep.main(["--python", "python", "--out", str(out), "--smoke"])
    data = json.loads(out.read_text())
    assert "emu-sv" in data["summary_error"] and "blocked" not in data
    assert len(data["runs"]) == 2 and data["budget_s"] == emu_sweep.BUDGET_S
    emu_sweep.main(["--python", "python", "--out", str(out), "--smoke"])
    assert len(calls) == 2 and len(json.loads(out.read_text())["runs"]) == 2


def test_resume_retries_a_low_memory_run(tmp_path, monkeypatch, quiet_machine):
    out = tmp_path / "results.json"
    refused = emu_sweep._record({"phase": "floor", "case": "layout-8-4.5-0", "engine": "emu-sv", "atoms": 8,
                                 "weighted": True, "min_um": 4.5, "dt": 10}, None, "low memory", "too little memory")
    out.write_text(json.dumps({"runs": [refused]}))
    calls = []
    monkeypatch.setattr(emu_sweep, "measure", lambda spec, python: calls.append(spec) or
                        emu_sweep._record(spec, 5.0, None, None))
    emu_sweep.main(["--python", "python", "--out", str(out), "--smoke"])
    assert len(calls) == 2 and all(r["error"] is None for r in json.loads(out.read_text())["runs"])


def test_adaptive_sweep_reaches_16_atoms_on_emu_sv(tmp_path, monkeypatch, quiet_machine):
    """emu-sv fails to converge at dt 10 from 4.0 µm down; the smaller step rescues every such run."""
    def fake(spec, python):
        if spec["engine"] == "emu-sv" and spec["dt"] == 10 and spec["min_um"] <= 4.0:
            return emu_sweep._record(spec, 20.0, "converge", "exponentiation did not converge")
        return emu_sweep._record(spec, 20.0, None, None)

    out = tmp_path / "results.json"
    monkeypatch.setattr(emu_sweep, "measure", fake)
    monkeypatch.setattr(emu_sweep, "campaign_problems", lambda: [])
    emu_sweep.main(["--python", "python", "--out", str(out)])
    data = json.loads(out.read_text())
    assert (data["raw_floor_um"], data["emu_min_um"]) == (4.25, 4.0)
    assert data["adaptive_dt"] == {"needed": True, "reliable_um": 4.5, "retries_ok": True}
    retried = sorted((r["atoms"], r["weighted"], r["dt"]) for r in data["runs"] if r["phase"] == "retry")
    assert retried == [(12, True, 4), (14, True, 4), (16, False, 4), (16, True, 4)]
    assert (data["emu_sv_max_atoms"], data["emu_max_atoms"]) == (16, 30)
    assert data["expected_s"]["emu-sv"] == [20, 60] and data["blocked"] is None
