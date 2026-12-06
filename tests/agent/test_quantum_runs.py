import json
import math
import os
import random
import sys
from itertools import combinations
from pathlib import Path
import threading
import time

import pytest

from qfit.agent import quantum_runs
from qfit.agent.quantum_runs import (CAP_NOTE, CAP_REACHED, CLOUD_BUSY, CLOUD_FIRST, CLOUD_OFF, DESCRIPTIONS,
                                     EMU_CAP_REACHED,
                                     EMU_CROWDED, EMU_LOCAL_TOO_BIG, EMU_MAX_ATOMS, EMU_SPARSE_EXPECTED_S,
                                     EMU_SPARSE_MAX_ATOMS, EMU_SPARSE_MAX_DEGREE, EMU_TOO_BIG,
                                     EMU_WEIGHTED_TOO_BIG, EXPECTED_S, LOCAL_TOO_BIG, SLOW_NOTE, SPLIT_NOT_YET,
                                     TOO_BIG, TOO_SLOW, TOO_SLOW_NO_CLOUD, WEIGHTED_TOO_BIG, JobCap, QuantumConfig,
                                     QuantumRuns, choose_backend, choose_engine, local_fast_enough, record_view)
from qfit.agent.errors import ToolError
from qfit.quantum.emu_sweep import layout
from qfit.quantum.emulator import CountsCache, Emulator
from qfit.quantum import placement
from qfit.quantum.placement import (APPROXIMATE, EDGES_MAX_LOST, EMU_MIN_UM, UNWEIGHTED, WEIGHTED_AFTER,
                                    WEIGHTED_LOCAL, Embedding, LocalEmulator, PasqalEmulator, build_sequence,
                                    embed_problem, min_spacing, parse_problem)
from qfit.quantum.placement import lost_share
from qfit.quantum.register import BLOCKADE_UM
from tests.conftest import SEQ, FakeClient, all_zero_counts, fake_runner
from tests.sample_problems import SAMPLE_NAMES, ceiling_case, sample_problems


class HostWorkspace:
    """The host side of a workspace: problem and result files only, no container."""

    def __init__(self, root):
        self.root = root
        for area in ("work", "quantum"):
            (root / area).mkdir(parents=True, exist_ok=True)


def grid(n=20, weights=None):
    nodes = [{"id": f"n{i}", "x": float(i % 5), "y": float(i // 5)} for i in range(n)]
    if weights:
        for node, w in zip(nodes, weights):
            node["weight"] = w
    return {"name": "Grid", "objective": "Pick spaced points", "nodes": nodes,
            "conflict": {"kind": "distance", "radius": 1.2}}


def path(weights=None, offset=0.0):
    nodes = [{"id": i, "x": x + offset, "y": 0.0} for i, x in zip("abc", (0.0, 1.0, 2.0))]
    for node, w in zip(nodes, weights or []):
        node["weight"] = w
    return {"name": "Path", "objective": "Pick", "nodes": nodes, "conflict": {"kind": "distance", "radius": 1.5}}


def setup(tmp_path, make_client=None, max_jobs=0, poll_s=0.01, emu_python=None, published=lambda: True):
    log = tmp_path / "jobs.jsonl"
    config = QuantumConfig(CountsCache(tmp_path / "counts.jsonl"), log, JobCap(log, max_jobs), make_client,
                           poll_s=poll_s, emu_python=emu_python)
    events = []
    runs = QuantumRuns(HostWorkspace(tmp_path / "ws"), config, events.append, published=published)
    return runs, config, events


def write(runs, name, problem):
    (runs.ws.root / "work" / name).write_text(json.dumps(problem))
    return f"/workspace/work/{name}"


def finish(runs, job_id, timeout=60):
    assert runs.done(job_id).wait(timeout)
    return runs.status(job_id)


def result_file(runs, job_id):
    return json.loads((runs.ws.root / "quantum" / f"{job_id}.json").read_text())


@pytest.mark.parametrize("args, expected", [
    ((10, True, "auto", True, True), ("local", True, "")),
    ((10, False, "auto", True, False), ("local", False, CAP_NOTE)),
    ((20, False, "auto", True, True), ("cloud", False, "")),
    ((20, True, "auto", True, True), WEIGHTED_TOO_BIG.format(n=20)),
    ((41, False, "auto", True, True), TOO_BIG.format(n=41)),
    ((41, True, "auto", True, True), TOO_BIG.format(n=41)),
    ((20, False, "auto", False, True), CLOUD_OFF),
    ((20, False, "auto", True, False), CAP_REACHED.format(max=7)),
    ((20, False, "auto", False, False, True), ("cloud", False, "")),
    ((20, True, "auto", False, False, True), WEIGHTED_TOO_BIG.format(n=20)),
    ((14, True, "local", False, False), ("local", True, "")),
    ((15, False, "local", True, True), LOCAL_TOO_BIG.format(n=15)),
    ((5, True, "cloud", True, True), ("cloud", False, "")),
    ((41, False, "cloud", True, True), TOO_BIG.format(n=41)),
    ((20, False, "cloud", False, True), CLOUD_OFF),
    ((20, False, "cloud", True, False), CAP_REACHED.format(max=7)),
    ((20, True, "cloud", False, False, True), ("cloud", False, "")),
])
def test_choose_backend_table(args, expected):
    if isinstance(expected, str):
        with pytest.raises(ToolError) as e:
            choose_backend(*args, max_jobs=7)
        assert str(e.value) == expected
    else:
        assert choose_backend(*args, max_jobs=7) == expected


@pytest.mark.parametrize("args, expected", [
    ((14, True, "auto", True, True), TOO_SLOW.format(n=14)),
    ((14, False, "auto", True, True), ("cloud", False, SLOW_NOTE)),
    ((14, False, "auto", False, True), TOO_SLOW_NO_CLOUD.format(n=14)),
    ((14, False, "auto", True, False), TOO_SLOW_NO_CLOUD.format(n=14)),
    ((14, False, "auto", False, False, True), ("cloud", False, SLOW_NOTE)),
    ((14, True, "local", True, True), TOO_SLOW.format(n=14)),
    # asked for the local emulator, an unweighted register too slow for it still runs while the cloud can take it
    ((14, False, "local", True, True), ("cloud", False, SLOW_NOTE)),
    ((14, False, "local", False, True), TOO_SLOW_NO_CLOUD.format(n=14)),
    ((14, False, "cloud", True, True), ("cloud", False, "")),
])
def test_close_atoms_skip_the_local_emulator(args, expected):
    if isinstance(expected, str):
        with pytest.raises(ToolError) as e:
            choose_backend(*args, max_jobs=7, spacing_um=3.1)
        assert str(e.value) == expected
    else:
        assert choose_backend(*args, max_jobs=7, spacing_um=3.1) == expected
    assert choose_backend(14, True, "auto", True, True, spacing_um=4.5) == ("local", True, "")


def test_local_spacing_limits():
    assert local_fast_enough(8, 1.5) and local_fast_enough(1, math.inf)
    assert local_fast_enough(12, 2.5) and not local_fast_enough(12, 2.4) and not local_fast_enough(9, 2.4)
    assert local_fast_enough(13, 3.0) and not local_fast_enough(13, 2.9)
    assert local_fast_enough(14, 4.5) and not local_fast_enough(14, 4.4) and not local_fast_enough(15, 10.0)
    # without weights: looser up to 10 atoms, as measured above that
    assert local_fast_enough(10, 2.0, weighted=False) and not local_fast_enough(10, 2.0)
    assert not local_fast_enough(10, 1.9, weighted=False) and local_fast_enough(8, 1.5, weighted=False)
    assert local_fast_enough(12, 2.9, weighted=False) and not local_fast_enough(12, 2.5, weighted=False)
    assert local_fast_enough(13, 3.0, weighted=False) and not local_fast_enough(14, 4.4, weighted=False)
    # the 10-atom downlink group, 2.27 µm at its closest, runs here without weights instead of queueing in the cloud
    assert choose_backend(10, False, "auto", True, True, spacing_um=2.27) == ("local", False, "")
    with pytest.raises(ToolError, match="without the weights"):
        choose_backend(10, True, "auto", True, True, spacing_um=2.27)
    assert min_spacing(embed_problem(parse_problem(path()))) > 0
    assert min_spacing(Embedding(["a"], {"a": (0.0, 0.0)}, "geometric", [])) == math.inf
    assert min_spacing(Embedding(["a", "b", "c"], {"a": (0.0, 0.0), "b": (3.0, 4.0), "c": (9.0, 0.0)}, "geometric",
                                 [])) == 5.0


def test_close_register_is_refused_or_sent_to_the_cloud(tmp_path):
    close = grid(14, [1.0 + i % 3 for i in range(14)])
    close["conflict"]["radius"] = 1.6  # neighbours 4.0 µm apart: above the floor, too close for a quick exact run
    assert EMU_MIN_UM <= min_spacing(embed_problem(parse_problem(close))) < 4.5
    runs, _, _ = setup(tmp_path)
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "w.json", close))
    assert str(e.value) == TOO_SLOW.format(n=14)
    assert "without the weights" in str(e.value) and "classical answer stands" not in str(e.value)
    client = FakeClient(counts_for=all_zero_counts)
    runs, _, _ = setup(tmp_path / "cloud", make_client=lambda: client, max_jobs=1)
    plain = {**close, "nodes": [{k: v for k, v in n.items() if k != "weight"} for n in close["nodes"]]}
    started = runs.start(write(runs, "p.json", plain))
    assert started["backend"] == "cloud" and finish(runs, started["job_id"])["state"] == "done"


def test_one_cloud_run_per_request(tmp_path):
    client = FakeClient(counts_for=all_zero_counts, never_finishes=True)
    runs, config, _ = setup(tmp_path, make_client=lambda: client, max_jobs=3)
    first = runs.start(write(runs, "a.json", grid(31)))
    assert first["backend"] == "cloud" and runs.turn == 0
    other = grid(31)
    other["nodes"][0]["x"] = -0.5
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "b.json", other))
    assert str(e.value) == CLOUD_BUSY
    replay = grid(31)
    replay["nodes"][0]["x"] = -1.0
    seq = build_sequence(embed_problem(parse_problem(replay)), None)
    config.cache.put(Emulator(None, emulator="EMU_MPS", runs=500, cache=config.cache).key(seq),
                     {"counts": {"0" * 31: 500}, "batch_id": "b-old"})
    replayed = runs.start(write(runs, "c.json", replay))
    assert finish(runs, replayed["job_id"])["replayed"]
    runs.new_turn()
    assert runs.turn == 1
    assert runs.start(write(runs, "b.json", other))["backend"] == "cloud"
    runs.close()


def test_cloud_waits_for_a_published_answer(tmp_path):
    published = [False]
    runs, _, _ = setup(tmp_path, make_client=lambda: FakeClient(counts_for=all_zero_counts), max_jobs=1,
                       published=lambda: published[0])
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "g.json", grid(31)))
    assert str(e.value) == CLOUD_FIRST
    local = runs.start(write(runs, "p.json", path()), shots=100)
    assert local["backend"] == "local" and finish(runs, local["job_id"])["state"] == "done"
    published[0] = True
    cloud = runs.start(write(runs, "g.json", grid(31)))
    assert cloud["backend"] == "cloud" and finish(runs, cloud["job_id"])["state"] == "done"


def test_fallback_cloud_route_waits_for_a_published_answer(tmp_path):
    close = grid(14)
    close["conflict"]["radius"] = 1.5  # neighbours 4.27 µm apart, too close for a quick exact run of 14 atoms
    assert 4.0 <= min_spacing(embed_problem(parse_problem(close))) < 4.5
    published = [False]
    runs, _, _ = setup(tmp_path, make_client=lambda: FakeClient(counts_for=all_zero_counts), max_jobs=1,
                       published=lambda: published[0])
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "p.json", close))
    assert str(e.value) == CLOUD_FIRST
    published[0] = True
    started = runs.start(write(runs, "p.json", close))
    assert (started["backend"], started["note"]) == ("cloud", SLOW_NOTE)
    assert finish(runs, started["job_id"])["state"] == "done"


def test_cap_counts_jobs_log_and_reservations(tmp_path):
    log = tmp_path / "jobs.jsonl"
    log.write_text('{"batch_id": "b0"}\n')
    cap, other = JobCap(log, 3), JobCap(log, 3)
    assert cap.used() == 1
    assert cap.reserve() and cap.reserve()
    assert not cap.reserve()
    cap.release()
    assert cap.reserve()
    cap.release(), cap.release(), cap.release()
    assert cap.reserve() and other.reserve()
    assert JobCap(tmp_path / "missing.jsonl", 1).used() == 0


def test_cached_cloud_result_served_after_cap(tmp_path):
    runs, config, _ = setup(tmp_path)
    seq = build_sequence(embed_problem(parse_problem(grid())), None)
    emulator = Emulator(None, emulator="EMU_MPS", runs=500, cache=config.cache)
    config.cache.put(emulator.key(seq), {"counts": {"0" * 20: 500}, "batch_id": "b-old"})
    started = runs.start(write(runs, "p.json", grid()))
    assert started["backend"] == "cloud"
    final = finish(runs, started["job_id"])
    assert final["state"] == "done" and final["replayed"]
    assert not config.jobs_log.exists()


def test_local_runs_in_niced_subprocess():
    emulator = LocalEmulator(100, None)
    res = emulator.run(SEQ)
    assert sum(res.counts.values()) == 100 and emulator.nice >= 10


def test_run_local_writes_result_and_events(tmp_path):
    runs, _, events = setup(tmp_path, max_jobs=1)
    started = runs.start(write(runs, "p.json", path([1, 3, 1])), shots=100)
    assert started == {"job_id": "q1", "backend": "local", "emulator": "QuTiP exact", "approximate": False, "atoms": 3,
                       "shots": 100, "weights_used": True, "expected_s": list(quantum_runs.EXPECTED_S["QuTiP exact"]),
                       "note": ""}
    final = finish(runs, "q1")
    assert final["state"] == "done"
    assert [e.data["state"] for e in events] == ["queued", "running", "done"]
    assert {e.type for e in events} == {"quantum.job"} and events[-1].data["emulator"] == "QuTiP exact"
    out = result_file(runs, "q1")
    assert out["facts"]["statements"] == [WEIGHTED_LOCAL] and out["facts"]["weights_used_in_quantum_run"]
    assert out["qubit_ids"] == ["a", "b", "c"] and sum(out["counts"].values()) == 100
    assert out["samples"][0]["count"] >= out["samples"][-1]["count"] and out["best"]["nodes"] == ["b"]
    best = out["best"]
    assert best["count"] == best["raw_count"] + best["repaired_count"] and best["raw_count"] <= best["feasible_shots"]
    assert all(r["count"] == r["raw_count"] + r["repaired_count"] for r in out["samples"])
    assert set(out["timings"]) == {"queued_s", "ran_s", "seconds"} and "mean" in out["random_control"]
    rec = out["record"]
    assert len(rec["readings"]["rows"]) == len(out["counts"]) and rec["pulse"]["local_weights"] is not None
    assert [i["id"] for i in rec["items"]] == out["qubit_ids"]
    assert rec["readings"]["random_best"] == out["random_control"]["max"]


def test_cloud_run_counts_against_cap(tmp_path):
    client = FakeClient(counts_for=all_zero_counts)
    runs, config, _ = setup(tmp_path, make_client=lambda: client, max_jobs=1)
    first = runs.start(write(runs, "a.json", grid()))
    assert first["backend"] == "cloud"
    final = finish(runs, first["job_id"])
    assert final["state"] == "done" and not final["replayed"]
    assert len(config.jobs_log.read_text().splitlines()) == 1
    out = result_file(runs, first["job_id"])
    assert out["facts"]["statements"] == [UNWEIGHTED] and out["emulator"] == "EMU_MPS"
    runs.new_turn()
    other = grid()
    other["nodes"][0]["x"] = -0.5
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "b.json", other))
    assert str(e.value) == CAP_REACHED.format(max=1)


def test_cap_reached_small_problem_runs_locally_with_note(tmp_path):
    runs, _, _ = setup(tmp_path, make_client=lambda: FakeClient(counts_for=all_zero_counts), max_jobs=0)
    started = runs.start(write(runs, "p.json", path()), shots=100)
    assert started["backend"] == "local" and started["note"] == CAP_NOTE
    assert finish(runs, started["job_id"])["state"] == "done"


def test_cloud_with_weights_applies_them_classically(tmp_path):
    client = FakeClient(counts={"101": 300, "010": 200})
    runs, _, _ = setup(tmp_path, make_client=lambda: client, max_jobs=1)
    started = runs.start(write(runs, "p.json", path([1, 3, 1])), backend="cloud")
    assert started["backend"] == "cloud" and not started["weights_used"]
    assert finish(runs, started["job_id"])["state"] == "done"
    out = result_file(runs, started["job_id"])
    facts = out["facts"]
    assert facts["statements"] == [WEIGHTED_AFTER]
    assert facts["weights_in_problem"] and facts["weights_need_local_detuning"]
    assert not facts["weights_used_in_quantum_run"]
    assert out["best"]["nodes"] == ["b"] and out["best"]["weight"] == 3.0
    assert "dmm" not in client.created[0]["serialized"]


def test_cloud_with_weights_record_has_no_local_detuning(tmp_path):
    client = FakeClient(counts={"101": 300, "010": 200})
    runs, _, _ = setup(tmp_path, make_client=lambda: client, max_jobs=1)
    started = runs.start(write(runs, "p.json", path([1, 3, 1])), backend="cloud")
    assert finish(runs, started["job_id"])["state"] == "done"
    rec = result_file(runs, started["job_id"])["record"]
    assert rec["pulse"]["local_depth"] is None and rec["pulse"]["local_weights"] is None
    assert [i["weight"] for i in rec["items"]] == [1.0, 3.0, 1.0]
    assert {r["bits"]: r["score"] for r in rec["readings"]["rows"]} == {"101": 2.0, "010": 3.0}


def test_record_view_fields(tmp_path):
    runs, _, _ = setup(tmp_path)
    runs.start(write(runs, "p.json", path()), shots=100)
    finish(runs, "q1")
    out = result_file(runs, "q1")
    view = record_view(out)
    assert list(view) == ["job_id", "backend", "emulator", "approximate", "settings", "batch_id", "atoms", "shots",
                          "timings", "replayed", "facts", "record"]
    assert view["record"] == out["record"] and view["job_id"] == "q1"
    assert view["batch_id"] == out["batch_id"] and view["batch_id"].startswith("local-")
    del out["record"]
    assert record_view(out) is None


def test_cloud_login_failure_is_plain(tmp_path):
    def broken():
        raise RuntimeError("login file mode 644")

    runs, _, events = setup(tmp_path, make_client=broken, max_jobs=1)
    started = runs.start(write(runs, "p.json", grid()))
    final = finish(runs, started["job_id"])
    assert final["state"] == "failed" and final["error"] == CLOUD_OFF
    assert "Traceback" not in json.dumps([e.data for e in events])
    assert runs.config.cap.reserve()  # the failed login gave its reservation back


def test_close_stops_threads(tmp_path):
    client = FakeClient(counts_for=all_zero_counts, never_finishes=True)
    runs, _, _ = setup(tmp_path, make_client=lambda: client, max_jobs=1)
    started = runs.start(write(runs, "p.json", grid()))
    deadline = time.monotonic() + 10
    while not client.created and time.monotonic() < deadline:
        time.sleep(0.01)
    runs.close()
    assert runs.done(started["job_id"]).is_set() and runs.status(started["job_id"])["state"] == "failed"
    assert client.cancelled
    assert not [t for t in threading.enumerate() if t.name.startswith("quantum-")]


def test_unknown_job_and_bad_problem(tmp_path):
    runs, _, _ = setup(tmp_path)
    with pytest.raises(ToolError):
        runs.status("q9")
    (runs.ws.root / "work" / "bad.json").write_text('{"name": "x"}')
    with pytest.raises(ToolError, match="objective"):
        runs.start("bad.json")


def test_record_fault_does_not_fail_the_run(tmp_path, monkeypatch, capsys):
    def broken(*args):
        raise ValueError("bad record")

    monkeypatch.setattr(quantum_runs, "run_record", broken)
    runs, _, _ = setup(tmp_path)
    runs.start(write(runs, "p.json", path()), shots=100)
    assert finish(runs, "q1")["state"] == "done"
    out = result_file(runs, "q1")
    assert out["counts"] and "record" not in out
    assert record_view(out) is None
    assert "bad record" in capsys.readouterr().err


T, F = True, False


@pytest.mark.parametrize("args, expected", [
    ((10, T, "auto", T, T), ("emu-sv", True, "")),
    ((16, F, "auto", F, F), ("emu-sv", False, "")),
    ((17, T, "auto", F, F), ("emu-mps", True, "")),
    ((30, T, "local", F, F), ("emu-mps", True, "")),
    ((31, F, "auto", T, T), ("EMU_MPS", False, "")),
    ((31, F, "auto", F, F, T), ("EMU_MPS", False, "")),
    ((31, T, "auto", T, T), EMU_WEIGHTED_TOO_BIG.format(n=31)),
    ((31, F, "local", T, T), EMU_LOCAL_TOO_BIG.format(n=31)),
    ((41, F, "auto", T, T), EMU_TOO_BIG.format(n=41)),
    ((41, F, "cloud", T, T), EMU_TOO_BIG.format(n=41)),
    ((31, F, "auto", F, T), CLOUD_OFF),
    ((5, F, "cloud", F, T), CLOUD_OFF),
    ((31, F, "auto", T, F), EMU_CAP_REACHED.format(max=7)),
    ((5, T, "cloud", T, T), ("EMU_MPS", False, "")),
    ((35, T, "cloud", T, T), ("EMU_MPS", False, "")),
])
def test_choose_engine_bands(args, expected):
    if isinstance(expected, str):
        with pytest.raises(ToolError) as e:
            choose_engine(*args, emu=True, max_jobs=7, spacing_um=1.0)
        assert str(e.value) == expected
    else:
        assert choose_engine(*args, emu=True, max_jobs=7, spacing_um=1.0) == expected
    with pytest.raises(ToolError, match="backend must be"):
        choose_engine(5, F, "fast", T, T, emu=True)
    assert choose_engine(10, T, "auto", T, T, max_jobs=7) == ("QuTiP exact", True, "")
    assert choose_engine(20, F, "auto", T, T, max_jobs=7) == ("EMU_MPS", False, "")


def emu_setup(tmp_path, monkeypatch, **kw):
    runner = fake_runner(tmp_path / "runner")
    monkeypatch.setattr(quantum_runs, "PasqalEmulator", lambda engine, shots, cache, python, **kw: PasqalEmulator(
        engine, shots, cache, python, runner=runner, memory=lambda: (8 * 1024**3, None), **kw))
    return setup(tmp_path, emu_python=sys.executable, **kw)


def test_emu_run_writes_engine_and_statements(tmp_path, monkeypatch):
    runs, _, events = emu_setup(tmp_path, monkeypatch)
    started = runs.start(write(runs, "p.json", path([1, 3, 1])), shots=100)
    assert started["emulator"] == "emu-sv" and started["backend"] == "local" and not started["approximate"]
    assert started["expected_s"] == list(EXPECTED_S["emu-sv"]) and started["weights_used"]
    assert finish(runs, started["job_id"])["state"] == "done"
    last = events[-1].data
    assert (last["emulator"], last["approximate"], last["settings"]) == ("emu-sv", False, {"dt": 10})
    out = result_file(runs, started["job_id"])
    assert (out["emulator"], out["approximate"], out["settings"]) == ("emu-sv", False, {"dt": 10})
    assert out["facts"]["statements"] == [WEIGHTED_LOCAL] and out["batch_id"].startswith("local-")

    big = runs.start(write(runs, "g.json", grid(17, [1.0 + i % 3 for i in range(17)])), shots=100)
    assert big["emulator"] == "emu-mps" and big["approximate"] and big["expected_s"] == list(EXPECTED_S["emu-mps"])
    assert finish(runs, big["job_id"])["state"] == "done"
    out = result_file(runs, big["job_id"])
    assert out["emulator"] == "emu-mps" and out["approximate"]
    assert out["settings"] == {"max_bond_dim": 32, "precision": 1e-4, "dt": 20}
    assert out["facts"]["statements"] == [WEIGHTED_LOCAL, APPROXIMATE]
    view = record_view(out)
    assert view["approximate"] is True and view["settings"] == out["settings"]


def test_emu_cap_reached_names_this_server(tmp_path, monkeypatch):
    runs, config, _ = emu_setup(tmp_path, monkeypatch, make_client=lambda: FakeClient(counts_for=all_zero_counts),
                                max_jobs=1)
    assert config.cap.reserve()  # another session is about to submit the site's last cloud run
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "p.json", grid(31)))
    assert str(e.value) == EMU_CAP_REACHED.format(max=1)


def test_sparse_problems_keep_emu_mps_past_the_size_limit():
    over, top = EMU_MAX_ATOMS + 1, EMU_SPARSE_MAX_ATOMS
    for atoms in (over, top):
        for requested in ("auto", "local"):
            assert choose_engine(atoms, T, requested, T, T, emu=True, degree=EMU_SPARSE_MAX_DEGREE) == (
                "emu-mps", True, "")
            with pytest.raises(ToolError) as e:
                choose_engine(atoms, F, requested, T, T, emu=True, degree=4.1)
            assert str(e.value) == EMU_CROWDED.format(n=atoms, degree=4.1)
            assert "classical answer stands" in str(e.value) and "too crowded" in str(e.value)
        # the cloud still takes a dense unweighted problem when asked for
        assert choose_engine(atoms, F, "cloud", T, T, emu=True, degree=9.0) == ("EMU_MPS", False, "")
    # the density rule only applies above EMU_MAX_ATOMS, and over EMU_SPARSE_MAX_ATOMS the cloud rules apply
    assert choose_engine(EMU_MAX_ATOMS, T, "auto", T, T, emu=True, degree=20.0) == ("emu-mps", True, "")
    assert choose_engine(top + 1, F, "auto", T, T, emu=True, degree=2.0) == ("EMU_MPS", False, "")
    with pytest.raises(ToolError) as e:
        choose_engine(top + 1, T, "auto", T, T, emu=True, degree=2.0)
    assert str(e.value) == EMU_WEIGHTED_TOO_BIG.format(n=top + 1)
    for sentence in (EMU_TOO_BIG, EMU_WEIGHTED_TOO_BIG, EMU_LOCAL_TOO_BIG, EMU_CAP_REACHED):
        assert f"up to {EMU_MAX_ATOMS} atoms, or {EMU_SPARSE_MAX_ATOMS} when" in sentence
    for sentence in (EMU_TOO_BIG, EMU_WEIGHTED_TOO_BIG):
        assert sentence.endswith(SPLIT_NOT_YET)
    assert SPLIT_NOT_YET in DESCRIPTIONS["run_quantum"]  # the agent may decide from the description and never call


def chain(n, extra=()):
    """n items in a cycle, plus extra conflict pairs, as an edges problem."""
    ids = [f"n{i}" for i in range(n)]
    edges = [[ids[i], ids[(i + 1) % n]] for i in range(n)] + [[ids[a], ids[b]] for a, b in extra]
    return {"name": "Chain", "objective": "Pick", "nodes": [{"id": i} for i in ids],
            "conflict": {"kind": "edges", "edges": edges}}


def test_dense_problem_over_the_limit_is_refused_through_the_tool(tmp_path, monkeypatch):
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    n = EMU_MAX_ATOMS + 1
    dense = chain(n, [(i, (i + k) % n) for i in range(n) for k in (2, 3)])  # degree 6
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "dense.json", dense))
    assert str(e.value) == EMU_CROWDED.format(n=n, degree=6.0)


@pytest.mark.parametrize("extra, places", [(0, True), (1, False)])
def test_ceiling_decides_run_or_refusal_through_the_tool(tmp_path, monkeypatch, extra, places):
    lost = math.floor(EDGES_MAX_LOST * 12) + extra
    data, layout = ceiling_case(lost)
    monkeypatch.setattr(placement, "_best_layout", lambda p, seeds, floor_um=EMU_MIN_UM, why=None: layout)
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    path_ = write(runs, "pairs.json", data)
    if places:
        started = runs.start(path_, shots=100)
        assert started["atoms"] == 24 and finish(runs, started["job_id"])["state"] == "done"
    else:
        with pytest.raises(ToolError, match="conflict pairs, more than") as e:
            runs.start(path_, shots=100)
        assert str(e.value).startswith("The problem could not be placed as atoms: placing it would lose")
        assert str(e.value).endswith("problem.")


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_built_in_samples_run_at_the_floor(tmp_path, monkeypatch, name):
    data = sample_problems()[name]
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    started = runs.start(write(runs, "sample.json", data), shots=100)
    assert finish(runs, started["job_id"])["state"] == "done"
    assert started["weights_used"] == any("weight" in n for n in data["nodes"])
    if name == "downlink30":  # 30 atoms with sparse conflicts: emu-mps, with the range measured on this sample
        assert started["atoms"] == EMU_SPARSE_MAX_ATOMS and started["emulator"] == "emu-mps"
        assert started["expected_s"] == list(EMU_SPARSE_EXPECTED_S)


def test_close_problem_is_refused_with_the_edges_form(tmp_path):
    gap = 0.16 / BLOCKADE_UM  # 0.16 µm once placed at radius 1
    close = {"name": "Stores", "objective": "Pick", "conflict": {"kind": "distance", "radius": 1},
             "nodes": [{"id": "a", "label": "Orange", "x": 0.0, "y": 0.0},
                       {"id": "b", "label": "Lemon", "x": gap, "y": 0.0},
                       {"id": "c", "label": "Lime", "x": 2.0, "y": 0.0}]}
    runs, _, _ = setup(tmp_path)
    with pytest.raises(ToolError) as e:
        runs.start(write(runs, "close.json", close))
    message = str(e.value)
    assert message.startswith("The problem could not be placed as atoms: Orange and Lemon would sit 0.2 µm apart")
    assert "may place the problem when its conflicts are sparse" in message and message.endswith("sparse.")


def test_waiting_names_another_session(tmp_path, monkeypatch):
    runs, _, events = emu_setup(tmp_path, monkeypatch)
    of = lambda job_id: [e.data for e in events if e.data["job_id"] == job_id]
    assert placement.LOCAL_SLOT.acquire(timeout=1)  # another session's run holds the slot
    try:
        runs.start(write(runs, "p.json", path([1, 3, 1])), shots=100)
        deadline = time.monotonic() + 5
        while not any(d["waiting"] for d in of("q1")) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [(d["state"], d["waiting"]) for d in of("q1")] == [("queued", False), ("queued", True)]
    finally:
        placement.LOCAL_SLOT.release()
    assert finish(runs, "q1")["state"] == "done"
    assert [(d["state"], d["waiting"]) for d in of("q1")][2:] == [("running", False), ("done", False)]

    # behind this session's own run, the job waits in the queue without naming another session
    runs.start(write(runs, "slow.json", path([1, 3, 1])), shots=105)  # the fake runner sleeps
    deadline = time.monotonic() + 5
    while of("q2")[-1]["state"] != "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    runs.start(write(runs, "next.json", path([1, 3, 1], offset=0.5)), shots=100)
    time.sleep(0.6)
    runs.close()
    assert of("q3") and not any(d["waiting"] for d in of("q3"))


def test_running_s_counts_only_the_time_spent_running(tmp_path, monkeypatch):
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    assert placement.LOCAL_SLOT.acquire(timeout=1)  # another session's run holds the slot
    try:
        runs.start(write(runs, "slow.json", path([1, 3, 1])), shots=105)  # the fake runner sleeps
        deadline = time.monotonic() + 5
        while not runs.status("q1")["waiting"] and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        waiting = runs.status("q1")
        assert waiting["state"] == "queued" and waiting["waiting"]
        assert waiting["running_s"] == 0 and waiting["elapsed_s"] >= 0.3
    finally:
        placement.LOCAL_SLOT.release()
    deadline = time.monotonic() + 5
    while runs.status("q1")["state"] != "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.3)
    running = runs.status("q1")
    assert not running["waiting"] and running["running_s"] >= 0.3
    assert running["elapsed_s"] >= running["running_s"] + 0.3  # the wait for the slot is not counted
    runs.close()


def test_slow_run_is_stopped_at_three_times_its_range(tmp_path, monkeypatch):
    monkeypatch.setitem(EXPECTED_S, "emu-sv", (0.1, 0.2))
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    runs.start(write(runs, "p.json", path([1, 3, 1])), shots=105)  # the fake runner sleeps
    assert runs.done("q1").wait(5)
    final = runs.status("q1")
    assert final["state"] == "failed" and final["error"] == (
        "Pasqal's emu-sv emulator was stopped after 0.6 seconds, three times as long as a run of this size usually "
        "takes.")


def test_slow_stop_follows_the_range_the_card_shows(tmp_path, monkeypatch):
    # 30 sparse atoms run on emu-mps under the sparse range, and the stop follows that range, not emu-mps's own
    monkeypatch.setitem(EXPECTED_S, "emu-mps", (0.1, 0.5))
    monkeypatch.setattr(quantum_runs, "EMU_SPARSE_EXPECTED_S", (0.1, 0.25))
    runs, _, _ = emu_setup(tmp_path, monkeypatch)
    started = runs.start(write(runs, "downlink.json", sample_problems()["downlink30"]), shots=105)
    assert started["emulator"] == "emu-mps" and started["expected_s"] == [0.1, 0.25]
    assert runs.done("q1").wait(5)
    final = runs.status("q1")
    assert final["state"] == "failed" and final["error"] == (
        "Pasqal's emu-mps emulator was stopped after 0.75 seconds, three times as long as a run of this size "
        "usually takes.")


RESULTS = json.loads(Path(placement.__file__).with_name("emu_sweep_results.json").read_text())
REAL = pytest.mark.skipif(not os.environ.get("QFIT_EMU_PYTHON"), reason="needs QFIT_EMU_PYTHON")
REAL_WAIT_S = placement.EMU_TIMEOUT_S + 60  # a real run is stopped well before this


def real_run(tmp_path, data):
    """Starts data on Pasqal's real emulators: the job's final status and what start returned, or the refusal."""
    runs, _, _ = setup(tmp_path, emu_python=os.environ["QFIT_EMU_PYTHON"])
    try:
        started = runs.start(write(runs, "problem.json", data))
    except ToolError as e:
        return None, None, str(e)
    return finish(runs, started["job_id"], REAL_WAIT_S), started, None


def assert_ran_in_range(final, started, refusal):
    assert refusal is None, refusal
    assert final["state"] == "done", final.get("error")
    assert final["elapsed_s"] <= started["expected_s"][1]


def assert_plain_refusal(refusal, final, words):
    assert refusal is not None, f"expected a refusal, the job ended {final['state']}"
    assert words in refusal and refusal.endswith(".") and "Traceback" not in refusal


@REAL
@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_real_samples_at_the_floor(tmp_path, name):
    assert_ran_in_range(*real_run(tmp_path, sample_problems()[name]))


def synthesised(n, spacing_um, seed, weighted=True, edges=False):
    """An xy problem at radius BLOCKADE_UM, one unit per µm, so it is placed exactly as layout(n, spacing_um, seed);
    or its edges form, which lists the pairs closer than BLOCKADE_UM."""
    xy = layout(n, spacing_um, seed)
    rng = random.Random(seed)
    nodes = [{"id": i, "x": x, "y": y, **({"weight": rng.uniform(1, 10)} if weighted else {})}
             for i, (x, y) in xy.items()]
    data = {"name": "Replay", "objective": "Pick", "nodes": nodes,
            "conflict": {"kind": "distance", "radius": BLOCKADE_UM}}
    if edges:
        data["nodes"] = [{k: v for k, v in node.items() if k not in ("x", "y")} for node in nodes]
        data["conflict"] = {"kind": "edges", "edges": [[a, b] for a, b in combinations(xy, 2)
                                                       if math.dist(xy[a], xy[b]) < BLOCKADE_UM]}
    return data


def closest_as_placed(p):
    coords = placement._placed(p.ids, placement._plane(p.ids, p.coords, p.geographic), BLOCKADE_UM / p.radius)
    return min(math.dist(coords[a], coords[b]) for a, b in combinations(p.ids, 2))


@REAL
@pytest.mark.parametrize("source, known", [
    pytest.param(lambda: synthesised(16, 1.98, 1), "refused", id="s01-q1"),
    pytest.param(lambda: synthesised(16, 1.98, 1, edges=True), None, id="s01-q1-edges"),
    pytest.param(lambda: synthesised(16, 2.02, 2), "refused", id="s01-q3"),
    pytest.param(lambda: synthesised(16, 2.02, 2, edges=True), None, id="s01-q3-edges"),
    pytest.param(lambda: synthesised(14, 2.11, 3, weighted=False), "refused", id="s05-q1"),
])
def test_campaign_replay(tmp_path, request, source, known):
    data = source()
    p = parse_problem(data)
    if p.radius is not None:
        places, words = closest_as_placed(p) >= EMU_MIN_UM, "may place the problem when its conflicts are sparse"
    else:
        share = RESULTS["edges"]["samples"]["edges15"] if request.node.callspec.id == "s04-q2" else lost_share(p)
        places, words = share <= EDGES_MAX_LOST, "conflict pairs, more than"
    if known is not None:
        assert places == (known == "done")
    outcome = real_run(tmp_path, data)
    if places:
        assert_ran_in_range(*outcome)
    else:
        final, _, refusal = outcome
        assert_plain_refusal(refusal, final, words)
