import json
import os
import random
import re
import sys
import threading
import time
from itertools import combinations
from math import dist, floor
from pathlib import Path

import pytest

from qfit.agent import quantum_runs
from qfit.quantum import placement
from qfit.quantum.decode import best_sample, random_control
from qfit.quantum.emu_sweep import layout
from qfit.quantum.emulator import CountsCache, Emulator
from qfit.quantum.placement import (DMM_DEPTH, EDGES_MAX_LOST, EMU_MIN_UM, LOW_MEMORY, MAX_NODES, TOO_CLOSE,
                                    LocalEmulator, PasqalEmulator, build_sequence, cgroup_headroom,
                                    detuning_weights, embed_problem, instance_of, lost_pairs, lost_share,
                                    min_spacing, mismatched_pairs, parse_problem, repaired_sets, run_record)
from qfit.quantum.register import BLOCKADE_UM, DELTA, DURATION_NS, OMEGA, EmbeddingError
from tests.conftest import fake_runner
from tests.sample_problems import SAMPLE_NAMES, ceiling_case, sample_problems

RESULTS = json.loads((Path(placement.__file__).with_name("emu_sweep_results.json")).read_text())
FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture(autouse=True)
def spring_layouts_keep_the_floor(monkeypatch):
    """Every spring embedding made in this file keeps its closest pair at the emulators' floor or wider."""
    spring = placement._spring

    def checked(p, seeds):
        e = spring(p, seeds)
        assert min_spacing(e) >= EMU_MIN_UM - 1e-9
        return e

    monkeypatch.setattr(placement, "_spring", checked)


def problem(nodes, conflict, **extra):
    return {"name": "Test", "objective": "Pick as many as possible", "nodes": nodes, "conflict": conflict, **extra}


def path(weights=None):
    nodes = [{"id": i, "x": x, "y": 0.0} for i, x in zip("abc", (0.0, 1.0, 2.0))]
    if weights:
        for n, w in zip(nodes, weights):
            n["weight"] = w
    return parse_problem(problem(nodes, {"kind": "distance", "radius": 1.5}))


def test_parse_problem_variants():
    planar = parse_problem(problem([{"id": "a", "x": 0, "y": 0}, {"id": "b", "x": 0.5, "y": 0, "label": "B"},
                                    {"id": "c", "x": 3, "y": 0}], {"kind": "distance", "radius": 1}))
    assert planar.ids == ["a", "b", "c"] and planar.labels == {"a": "a", "b": "B", "c": "c"}
    assert planar.edges == [("a", "b")] and not planar.geographic and planar.weights is None

    geo = parse_problem(problem([{"id": "p", "lat": 45.0, "lon": 5.0, "weight": 2},
                                 {"id": "q", "lat": 45.1, "lon": 5.0, "weight": 1}],
                                {"kind": "distance", "radius": 20}))
    assert geo.geographic and geo.edges == [("p", "q")] and geo.weights == {"p": 2.0, "q": 1.0}

    edges = parse_problem(problem([{"id": "a"}, {"id": "b"}, {"id": "c"}],
                                  {"kind": "edges", "edges": [["a", "b"], ["b", "c"]]}))
    assert edges.coords is None and edges.radius is None and edges.edges == [("a", "b"), ("b", "c")]

    cases = {
        "nodes[1].id": problem([{"id": "a"}, {"id": "a"}], {"kind": "edges", "edges": []}),
        "conflict.edges[0]": problem([{"id": "a"}, {"id": "b"}], {"kind": "edges", "edges": [["a", "z"]]}),
        "nodes[1]": problem([{"id": "a", "x": 0, "y": 0}, {"id": "b", "lat": 1, "lon": 1}],
                            {"kind": "distance", "radius": 1}),
        "conflict.radius": problem([{"id": "a", "x": 0, "y": 0}], {"kind": "distance"}),
        "nodes[1].weight": problem([{"id": "a", "weight": 1}, {"id": "b"}], {"kind": "edges", "edges": []}),
        "nodes": problem([{"id": str(i)} for i in range(MAX_NODES + 1)], {"kind": "edges", "edges": []}),
    }
    for field, bad in cases.items():
        with pytest.raises(ValueError, match="^" + re.escape(field)):
            parse_problem(bad)


def test_geometric_embedding_maps_radius_to_blockade():
    r = 2.0
    p = parse_problem(problem([{"id": "a", "x": 0, "y": 0}, {"id": "b", "x": 0.9 * r, "y": 0},
                               {"id": "c", "x": 2 * r, "y": 0}], {"kind": "distance", "radius": r}))
    e = embed_problem(p)
    c = e.coords_um
    assert e.method == "geometric" and e.mismatches == 0 and e.qubit_ids == ["a", "b", "c"]
    assert dist(c["a"], c["b"]) < BLOCKADE_UM < dist(c["b"], c["c"]) < dist(c["a"], c["c"])
    assert dist(c["a"], c["c"]) == pytest.approx(2 * BLOCKADE_UM)


def test_spring_embedding_counts_mismatches():
    ids = [str(i) for i in range(5)]
    cycle = parse_problem(problem([{"id": i} for i in ids],
                                  {"kind": "edges", "edges": [[ids[i], ids[(i + 1) % 5]] for i in range(5)]}))
    e = embed_problem(cycle)
    assert e.method == "spring" and e.mismatches == 0

    star = parse_problem(problem([{"id": "hub"}] + [{"id": f"l{i}"} for i in range(7)],
                                 {"kind": "edges", "edges": [["hub", f"l{i}"] for i in range(7)]}))
    assert embed_problem(star).mismatches >= 1


def test_embedding_failure_plain_reason():
    p = parse_problem(problem([{"id": "a", "label": "Depot A", "x": 1, "y": 1},
                               {"id": "b", "label": "Depot B", "x": 1, "y": 1}], {"kind": "distance", "radius": 1}))
    with pytest.raises(EmbeddingError, match="Depot A and Depot B"):
        embed_problem(p)


def test_weighted_sequence_has_dmm():
    p = path([1, 3, 1])
    seq = build_sequence(embed_problem(p), p.weights)
    assert "dmm_0" in seq.declared_channels
    weights = seq._schedule["dmm_0"].detuning_map.get_qubit_weight_map(seq.register.qubits)
    assert weights == pytest.approx({"a": 2 / 3, "b": 0.0, "c": 2 / 3})
    assert "dmm_0" not in build_sequence(embed_problem(p), None).declared_channels


def top_set(p, weights_on, shots=300):
    e = embed_problem(p)
    res = LocalEmulator(shots, None).run(build_sequence(e, p.weights if weights_on else None))
    return repaired_sets(instance_of(p), e.qubit_ids, res.counts)[0]


def test_local_path_weights_change_answer():
    unweighted = top_set(path(), False)
    assert unweighted["nodes"] == ["a", "c"]
    weighted = top_set(path([1, 3, 1]), True)
    assert weighted["nodes"] == ["b"] and weighted["count"] >= 0.6 * 300


def test_local_cache_replays(tmp_path, monkeypatch):
    p = path()
    seq = build_sequence(embed_problem(p), None)
    cache = CountsCache(tmp_path / "counts.jsonl")
    first = LocalEmulator(100, cache).run(seq)
    assert not first.replayed and first.batch_id == f"local-{first.key[:12]}" and first.ran_s > 0
    monkeypatch.setattr(placement.subprocess, "Popen", None)  # a replay must not start a process
    again = LocalEmulator(100, CountsCache(tmp_path / "counts.jsonl")).run(seq)
    assert again.replayed and again.counts == first.counts and again.key == first.key


def test_instance_of_planar_defaults():
    inst = instance_of(path())
    assert inst.weights == {"a": 1.0, "b": 1.0, "c": 1.0}
    assert {(s.lat, s.lon) for s in inst.sites} == {(0.0, 0.0)} and sorted(inst.graph.edges) == [("a", "b"), ("b", "c")]


def test_geographic_pair_near_the_radius_stays_native():
    # About 30.02 km by great circle and 29.97 km in the local projection: the edge follows the projection.
    p = parse_problem(problem([{"id": "a", "lat": 45.0, "lon": 5.0}, {"id": "b", "lat": 45.0, "lon": 5.3818},
                               {"id": "c", "lat": 45.2697, "lon": 5.0}], {"kind": "distance", "radius": 30}))
    assert embed_problem(p).mismatches == 0


def test_edge_entries_must_be_ids():
    with pytest.raises(ValueError, match=re.escape("conflict.edges[0]")):
        parse_problem(problem([{"id": "a"}, {"id": "b"}], {"kind": "edges", "edges": [[["a"], "b"]]}))


def test_local_runs_wait_for_the_site_wide_slot():
    seq = build_sequence(embed_problem(path()), None)
    statuses, results = [], []
    assert placement.LOCAL_SLOT.acquire(timeout=1)  # another session's solve holds the slot
    try:
        t = threading.Thread(target=lambda: results.append(
            LocalEmulator(100, None).run(seq, lambda s, _: statuses.append(s))))
        t.start()
        time.sleep(0.6)
        assert statuses == ["WAITING"] and results == []  # still queued, and said once that it waits
    finally:
        placement.LOCAL_SLOT.release()
    t.join(60)
    assert statuses == ["WAITING", "RUNNING"] and results and sum(results[0].counts.values()) == 100


def test_free_slot_reports_running_only():
    statuses = []
    LocalEmulator(100, None).run(build_sequence(embed_problem(path()), None), lambda s, _: statuses.append(s))
    assert statuses == ["RUNNING"]


def test_stop_while_waiting_for_the_slot():
    seq = build_sequence(embed_problem(path()), None)
    stop = threading.Event()
    assert placement.LOCAL_SLOT.acquire(timeout=1)
    try:
        stop.set()
        with pytest.raises(RuntimeError, match="stopped before it started"):
            LocalEmulator(100, None).run(seq, stop=stop)
    finally:
        placement.LOCAL_SLOT.release()


def test_samples_count_raw_and_repaired_shots_apart():
    # a-b-c path: "101" is {a, c} as measured; "111" only becomes {a, c} once b is dropped; "010" is {b}
    inst = instance_of(path([2, 1, 2]))  # b is the lightest, so repair drops it
    rows = repaired_sets(inst, ["a", "b", "c"], {"101": 71, "111": 2, "010": 5})
    assert rows[0] == {"nodes": ["a", "c"], "count": 73, "raw_count": 71, "repaired_count": 2, "weight": 4.0}
    assert rows[1] == {"nodes": ["b"], "count": 5, "raw_count": 5, "repaired_count": 0, "weight": 1.0}
    only_repaired = repaired_sets(inst, ["a", "b", "c"], {"111": 4})
    assert only_repaired == [{"nodes": ["a", "c"], "count": 4, "raw_count": 0, "repaired_count": 4, "weight": 4.0}]


def test_parse_problem_weight_label():
    nodes = [{"id": "a", "weight": 2}, {"id": "b", "weight": 1}]
    edges = {"kind": "edges", "edges": [["a", "b"]]}
    assert parse_problem(problem(nodes, edges, weight_label=" weekly pallets ")).weight_label == "weekly pallets"
    assert parse_problem(problem(nodes, edges)).weight_label is None
    assert parse_problem(problem(nodes, edges, weight_label="  ")).weight_label is None
    with pytest.raises(ValueError, match="^weight_label:"):
        parse_problem(problem(nodes, edges, weight_label=3))


def star():
    return parse_problem(problem([{"id": "hub"}] + [{"id": f"l{i}"} for i in range(7)],
                                 {"kind": "edges", "edges": [["hub", f"l{i}"] for i in range(7)]}))


def test_mismatched_pairs_listed():
    assert mismatched_pairs({"a": (0, 0), "b": (1, 0), "c": (20, 0)}, [("a", "c")]) == [("a", "b"), ("a", "c")]
    emb = embed_problem(star())
    assert emb.method == "spring" and emb.mismatches == len(emb.mismatched) > 0


def towns(weights=None, label=None):
    nodes = [{"id": i, "label": name, "lat": lat, "lon": -1.5}
             for i, name, lat in zip("abc", ("Alford", "Bexley", "Carlton"), (52.0, 52.2, 52.4))]
    for n, w in zip(nodes, weights or []):
        n["weight"] = w
    extra = {"weight_label": label} if label else {}
    return parse_problem(problem(nodes, {"kind": "distance", "radius": 30}, **extra))


def record_of(p, counts, weights_used=False, emb=None):
    emb = emb or embed_problem(p)
    inst = instance_of(p)
    best = best_sample(inst, emb.qubit_ids, counts)
    control = random_control(inst, emb.qubit_ids, counts)
    return run_record(p, emb, inst, weights_used, counts, best, control), emb, best, control


def test_run_record_weighted_geographic():
    p = towns([2, 1, 2], "weekly pallets")
    rec, emb, best, control = record_of(p, {"101": 60, "111": 30, "010": 10}, weights_used=True)
    assert set(rec) == {"items", "weight_label", "conflicts", "register", "pulse", "readings"}
    assert rec["items"] == [{"atom": 0, "id": "a", "label": "Alford", "weight": 2.0},
                            {"atom": 1, "id": "b", "label": "Bexley", "weight": 1.0},
                            {"atom": 2, "id": "c", "label": "Carlton", "weight": 2.0}]
    assert rec["weight_label"] == "weekly pallets"
    conflicts = rec["conflicts"]
    assert conflicts["geographic"] and conflicts["radius"] == 30.0
    assert conflicts["pairs"] == [["a", "b"], ["b", "c"]]
    assert conflicts["coords"] == {"a": [52.0, -1.5], "b": [52.2, -1.5], "c": [52.4, -1.5]}
    reg = rec["register"]
    assert reg["method"] == "geometric" and reg["blockade_um"] == BLOCKADE_UM and reg["mismatched"] == []
    assert reg["scale_um_per_unit"] == pytest.approx(BLOCKADE_UM / 30) and reg["unit"] == "km"
    assert reg["atoms_um"] == [[round(x, 3), round(y, 3)] for x, y in (emb.coords_um[i] for i in emb.qubit_ids)]
    pulse = rec["pulse"]
    assert pulse["duration_ns"] == DURATION_NS and pulse["amplitude"] == OMEGA and pulse["detuning"] == DELTA
    assert pulse["local_depth"] == DMM_DEPTH
    assert pulse["local_weights"] == [detuning_weights(emb, p.weights)[i] for i in emb.qubit_ids] == [0.0, 0.5, 0.0]
    rows = {r["bits"]: r for r in rec["readings"]["rows"]}
    assert [r["bits"] for r in rec["readings"]["rows"]] == ["101", "111", "010"]
    assert rows["111"] == {"bits": "111", "count": 30, "chosen": ["a", "b", "c"], "kept": False, "closed": ["b"],
                           "items": ["a", "c"], "score": 4.0}
    assert rows["101"]["kept"] is True and rows["101"]["closed"] == [] and rows["101"]["items"] == ["a", "c"]
    assert rows["010"]["score"] == 1.0
    readings = rec["readings"]
    assert readings["feasible"] == best.feasible_shots == 70 and readings["shots"] == 100
    assert readings["best"] == {"items": ["a", "c"], "score": 4.0, "count": 90}
    assert readings["random_best"] == control["max"] and readings["random_shots"] == control["shots"]


def test_run_record_unweighted_edges():
    p = parse_problem(problem([{"id": "a"}, {"id": "b"}, {"id": "c"}],
                              {"kind": "edges", "edges": [["a", "b"], ["b", "c"]]}))
    rec, _, _, _ = record_of(p, {"101": 50, "111": 30, "010": 20})
    assert [i["weight"] for i in rec["items"]] == [None, None, None] and rec["weight_label"] is None
    assert rec["pulse"]["local_depth"] is None and rec["pulse"]["local_weights"] is None
    assert rec["register"]["scale_um_per_unit"] is None and rec["register"]["unit"] is None
    assert rec["conflicts"]["coords"] is None and rec["conflicts"]["radius"] is None
    assert all(r["score"] == len(r["items"]) for r in rec["readings"]["rows"])
    assert rec["readings"]["best"]["score"] == 2.0


def test_run_record_single_atom_no_conflicts():
    p = parse_problem(problem([{"id": "solo", "x": 0, "y": 0}], {"kind": "distance", "radius": 1}))
    rec, _, _, _ = record_of(p, {"1": 400, "0": 100})
    assert len(rec["items"]) == 1 and rec["conflicts"]["pairs"] == [] and rec["register"]["mismatched"] == []
    assert all(r["kept"] for r in rec["readings"]["rows"])
    assert rec["register"]["unit"] is None and rec["register"]["scale_um_per_unit"] == BLOCKADE_UM


def test_run_record_embedded():
    p = star()
    rec, emb, _, _ = record_of(p, {"10000000": 30, "01111111": 50, "11000000": 20})
    reg = rec["register"]
    assert reg["method"] == "spring" and reg["scale_um_per_unit"] is None and reg["unit"] is None
    edges = {frozenset(e) for e in p.edges}
    assert [(m["a"], m["b"]) for m in reg["mismatched"]] == emb.mismatched
    for m in reg["mismatched"]:
        d = dist(emb.coords_um[m["a"]], emb.coords_um[m["b"]])
        assert m["conflict"] == (frozenset((m["a"], m["b"])) in edges)
        assert m["blockaded"] == (d < BLOCKADE_UM) and m["distance"] is None and m["distance_um"] == d
    assert rec["readings"]["best"]["items"] == [f"l{i}" for i in range(7)]


def test_local_queued_time_counts_the_slot_wait():
    seq = build_sequence(embed_problem(path()), None)
    assert placement.LOCAL_SLOT.acquire(timeout=1)
    threading.Timer(0.5, placement.LOCAL_SLOT.release).start()
    res = LocalEmulator(100, None).run(seq)
    assert res.queued_s >= 0.4


PLENTY = 8 * 1024**3


def pasqal(tmp_path, engine="emu-sv", shots=100, cache=None, available=PLENTY, headroom=None, timeout_s=None):
    return PasqalEmulator(engine, shots, cache, sys.executable, runner=fake_runner(tmp_path / "runner"),
                          memory=lambda: (available, headroom), timeout_s=timeout_s)


def seen(tmp_path):
    return json.loads((tmp_path / "runner" / "seen.json").read_text())


def gone(tmp_path):
    pid = int((tmp_path / "runner" / "pid").read_text())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_pasqal_launch_is_niced_and_capped(tmp_path):
    seq = build_sequence(embed_problem(path()), None)
    emulator = pasqal(tmp_path, "emu-mps")
    res = emulator.run(seq)
    assert res.counts == {"000": 100} and res.batch_id.startswith("local-") and not res.replayed
    saw = seen(tmp_path)
    request = saw["request"]
    assert request["emulator"] == "mps" and request["shots"] == 100
    assert (request["max_bond_dim"], request["precision"], request["dt"]) == (32, 1e-4, 20)
    assert saw["nice"] >= 10 and emulator.nice >= 10 and emulator.version == "emu-fake 1.0"
    assert saw["env"] == {"OMP_NUM_THREADS": "3", "MKL_NUM_THREADS": "3", "OPENBLAS_NUM_THREADS": "3"}


def test_pasqal_reply_after_log_lines(tmp_path):
    seq = build_sequence(embed_problem(path()), None)
    assert pasqal(tmp_path, shots=101).run(seq).counts == {"000": 101}


def test_pasqal_runner_failure_is_plain(tmp_path):
    seq = build_sequence(embed_problem(path()), None)
    cases = {102: "Pasqal's emu-sv emulator stopped with an error (boom).",
             103: "Pasqal's emu-sv emulator returned no result.",
             104: "Pasqal's emu-sv emulator was stopped because the server ran short of memory."}
    for shots, message in cases.items():
        with pytest.raises(RuntimeError) as e:
            pasqal(tmp_path, shots=shots).run(seq)
        assert str(e.value) == message


def fake_unit(tmp_path, limit, current, inactive_file):
    cgroup = tmp_path / "cgroup"
    cgroup.write_text("0::/u.slice\n")
    unit = tmp_path / "u.slice"
    unit.mkdir(exist_ok=True)
    (unit / "memory.max").write_text(f"{limit}\n")
    (unit / "memory.current").write_text(f"{current}\n")
    (unit / "memory.stat").write_text(f"anon 123\ninactive_file {inactive_file}\nactive_file 456\n")
    return cgroup, unit


def test_free_memory_counts_the_unit_limit(tmp_path):
    # reclaimable page cache does not count against the headroom
    cgroup, unit = fake_unit(tmp_path, 3000000000, 1000000000, 0)
    assert cgroup_headroom(tmp_path, cgroup) == 2000000000
    cgroup, unit = fake_unit(tmp_path, 3000000000, 1000000000, 400000000)
    assert cgroup_headroom(tmp_path, cgroup) == 2400000000
    # no limit, or nothing to read, skips the check inside the unit
    (unit / "memory.max").write_text("max\n")
    assert cgroup_headroom(tmp_path, cgroup) is None
    (unit / "memory.max").unlink()
    assert cgroup_headroom(tmp_path, cgroup) is None
    assert cgroup_headroom(tmp_path, tmp_path / "missing") is None


def test_memory_rule_floors_the_machine_and_sizes_the_unit(tmp_path):
    MiB = 1024**2
    for engine, estimate in placement.EMU_MEMORY_BYTES.items():
        def refused(available, headroom):
            try:
                pasqal(tmp_path, engine, available=available, headroom=headroom)._before_launch()
            except RuntimeError as e:
                assert str(e) == LOW_MEMORY
                return True
            return False
        # the 1.5 GB floor applies to the machine's available memory only
        floor = placement.MEMORY_FLOOR_BYTES + estimate
        assert placement.MEMORY_FLOOR_BYTES == 1536 * MiB
        assert refused(floor - 1, None) and not refused(floor, None)
        # inside the unit a run needs only its estimate plus 256 MiB
        assert refused(PLENTY, estimate + 256 * MiB - 1) and not refused(PLENTY, estimate + 256 * MiB)
        # a unit using about 900 MiB under MemoryMax=3000M, with 8 GB free on the machine, can still run
        cgroup, _ = fake_unit(tmp_path, 3000 * MiB, 900 * MiB, 0)
        assert not refused(8 * 1024**3, cgroup_headroom(tmp_path, cgroup))


def test_pasqal_timeout_and_stop(tmp_path, monkeypatch):
    seq = build_sequence(embed_problem(path()), None)
    emulator = pasqal(tmp_path, shots=105, timeout_s=0.5)
    with pytest.raises(TimeoutError) as e:
        emulator.run(seq)
    assert str(e.value) == ("Pasqal's emu-sv emulator was stopped after 0.5 seconds, three times as long as a run of "
                            "this size usually takes.")
    assert gone(tmp_path)

    monkeypatch.setattr(placement, "EMU_TIMEOUT_S", 0.5)  # read at call time, so the ceiling follows the constant
    with pytest.raises(TimeoutError) as e:
        pasqal(tmp_path, shots=105).run(seq)
    assert str(e.value) == "Pasqal's emu-sv emulator did not finish within 0.5 seconds."
    assert gone(tmp_path)

    stop = threading.Event()
    stopping = pasqal(tmp_path, shots=105)
    (tmp_path / "runner" / "pid").unlink()

    def stop_once_started():
        while not (tmp_path / "runner" / "pid").exists():
            time.sleep(0.05)
        stop.set()

    threading.Thread(target=stop_once_started, daemon=True).start()
    with pytest.raises(RuntimeError, match="^The local run was stopped.$"):
        stopping.run(seq, stop=stop)
    assert gone(tmp_path)


def test_pasqal_low_memory_is_refused_before_launch(tmp_path):
    seq = build_sequence(embed_problem(path()), None)
    statuses = []
    with pytest.raises(RuntimeError) as e:
        pasqal(tmp_path, available=2 * 1024**3).run(seq, lambda s, _: statuses.append(s))
    assert str(e.value) == LOW_MEMORY and statuses == []
    assert not (tmp_path / "runner" / "seen.json").exists()
    assert placement.LOCAL_SLOT.acquire(blocking=False)
    placement.LOCAL_SLOT.release()


def test_cache_keys_separate_engines(tmp_path):
    seq = build_sequence(embed_problem(path()), None)
    cache = CountsCache(tmp_path / "counts.jsonl")
    qutip = LocalEmulator(100, cache)
    keys = {qutip.key(seq), pasqal(tmp_path, "emu-sv").key(seq), pasqal(tmp_path, "emu-mps").key(seq),
            Emulator(None, emulator="EMU_MPS", runs=100).key(seq)}
    assert len(keys) == 4
    cache.put(qutip.key(seq), {"counts": {"010": 100}, "batch_id": "local-qutip"})
    first = pasqal(tmp_path, cache=cache).run(seq)
    assert not first.replayed and first.counts == {"000": 100}
    row = cache.get(first.key)
    assert row["emulator"] == "emu-sv" and row["settings"] == {"dt": 10} and row["version"] == "emu-fake 1.0"
    (tmp_path / "runner" / "seen.json").unlink()
    again = pasqal(tmp_path, cache=CountsCache(tmp_path / "counts.jsonl")).run(seq)
    assert again.replayed and again.counts == first.counts
    assert not (tmp_path / "runner" / "seen.json").exists()


def built_python(root, marker=True):
    python = root / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    if marker:
        (root / ".qfit-ok").write_text("")
    return python


def test_emu_python_lookup(tmp_path, capsys):
    ready, unmarked = built_python(tmp_path / "ready"), built_python(tmp_path / "unmarked", marker=False)
    missing = tmp_path / "missing" / "bin" / "python"
    assert placement.emu_python({"QFIT_EMU_PYTHON": str(ready)}, missing) == str(ready)
    assert capsys.readouterr().err == ""
    for bad in (unmarked, missing):
        assert placement.emu_python({"QFIT_EMU_PYTHON": str(bad)}, ready) is None
        err = capsys.readouterr().err
        assert "QFIT_EMU_PYTHON" in err and err.count("\n") == 1
    assert placement.emu_python({}, ready) == str(ready)
    assert placement.emu_python({}, missing) is None
    assert placement.emu_python({}, unmarked) is None
    assert capsys.readouterr().err == ""


@pytest.mark.skipif(not os.environ.get("QFIT_EMU_PYTHON"), reason="needs QFIT_EMU_PYTHON")
@pytest.mark.parametrize("engine", ["emu-sv", "emu-mps"])
def test_real_pasqal_emulators(engine):
    nodes = [{"id": i, "x": x, "y": 0.0, "weight": w} for i, x, w in zip("abcd", (0, 1, 2, 3), (1, 3, 1, 3))]
    p = parse_problem(problem(nodes, {"kind": "distance", "radius": 1.5}))
    e = embed_problem(p)
    res = PasqalEmulator(engine, 200, None, os.environ["QFIT_EMU_PYTHON"]).run(build_sequence(e, p.weights))
    assert sum(res.counts.values()) == 200 and all(len(k) == 4 for k in res.counts)
    # unweighted, the two alternating sets tie, so picking b and d shows the weights reached the run
    assert repaired_sets(instance_of(p), e.qubit_ids, res.counts)[0]["nodes"] == ["b", "d"]


@pytest.mark.skipif(not os.environ.get("QFIT_EMU_PYTHON"), reason="needs QFIT_EMU_PYTHON")
@pytest.mark.parametrize("engine, n", [("emu-sv", quantum_runs.EMU_SV_MAX_ATOMS), ("emu-mps", 20)])
def test_real_emulators_at_the_floor(engine, n):
    """The densest register each engine takes, its closest pair at the floor, converges within the engine's range."""
    coords = layout(n, EMU_MIN_UM, 0)
    rng = random.Random(0)
    weights = {i: rng.uniform(1, 10) for i in coords}
    e = placement.Embedding(list(coords), coords, "geometric", [])
    res = PasqalEmulator(engine, 500, None, os.environ["QFIT_EMU_PYTHON"]).run(build_sequence(e, weights))
    assert sum(res.counts.values()) == 500
    assert res.ran_s <= quantum_runs.EXPECTED_S[engine][1]


def stores(*xs, names=("Store A", "Store B")):
    """Stores along a line with radius 1, so one unit of x is BLOCKADE_UM (6.40 µm) as atoms."""
    return parse_problem(problem([{"id": n, "label": n, "x": x, "y": 0.0} for n, x in zip(names, xs)],
                                 {"kind": "distance", "radius": 1}))


def test_floor_refuses_the_closest_pair():
    near = 0.9 * EMU_MIN_UM / BLOCKADE_UM  # Store C and Store D, listed first, also sit under the floor
    p = stores(0.0, near, 2.0, 2.025, names=("Store C", "Store D", "Store A", "Store B"))
    with pytest.raises(EmbeddingError) as e:
        embed_problem(p)
    assert str(e.value) == TOO_CLOSE.format(a="Store A", b="Store B", d=0.025 * BLOCKADE_UM, floor=EMU_MIN_UM)
    assert not str(e.value).endswith(".")


def test_floor_edges():
    at = EMU_MIN_UM / BLOCKADE_UM
    assert min_spacing(embed_problem(stores(0.0, at))) == pytest.approx(EMU_MIN_UM)
    with pytest.raises(EmbeddingError, match="^Store A and Store B would sit 3.2 µm apart"):
        embed_problem(stores(0.0, (EMU_MIN_UM - 0.01) / BLOCKADE_UM))
    with pytest.raises(EmbeddingError, match="^Store A and Store B would sit 0.0 µm apart"):
        embed_problem(stores(1.0, 1.0))
    solo = parse_problem(problem([{"id": "solo", "x": 0, "y": 0}], {"kind": "distance", "radius": 1}))
    assert embed_problem(solo).qubit_ids == ["solo"]


def cycle():
    ids = [str(i) for i in range(5)]
    return parse_problem(problem([{"id": i} for i in ids],
                                 {"kind": "edges", "edges": [[ids[i], ids[(i + 1) % 5]] for i in range(5)]}))


def test_edges_layout_keeps_the_floor():
    p = cycle()
    e = embed_problem(p)
    assert e.method == "spring" and lost_pairs(e, p.edges) == 0 and e.mismatches == 0
    assert min_spacing(e) >= EMU_MIN_UM - 1e-9


def test_star_places_every_leaf():
    p = star()
    e = embed_problem(p)
    assert lost_pairs(e, p.edges) == 0
    blockaded_leaves = [(a, b) for a, b in e.mismatched if dist(e.coords_um[a], e.coords_um[b]) < BLOCKADE_UM]
    assert blockaded_leaves == e.mismatched and e.mismatches > 0
    assert all(a != "hub" and b != "hub" for a, b in e.mismatched)


@pytest.mark.parametrize("extra, places", [(0, True), (1, False)])
def test_ceiling_decides_run_or_refusal(monkeypatch, extra, places):
    lost = floor(EDGES_MAX_LOST * 12) + extra  # just inside the ceiling, then one pair beyond it
    data, layout = ceiling_case(lost)
    p = parse_problem(data)
    assert lost_pairs(layout, p.edges) == lost
    monkeypatch.setattr(placement, "_best_layout", lambda p, seeds, floor_um=EMU_MIN_UM, why=None: layout)
    if places:
        assert embed_problem(p) is layout
    else:
        with pytest.raises(EmbeddingError, match="conflict pairs, more than") as e:
            embed_problem(p)
        assert str(e.value).startswith(f"placing it would lose {lost} of its 12 conflict pairs")


def test_lost_share_never_raises():
    ids = [str(i) for i in range(12)]
    complete = parse_problem(problem([{"id": i} for i in ids],
                                     {"kind": "edges", "edges": [[a, b] for a, b in combinations(ids, 2)]}))
    assert lost_share(complete) > 0.40
    assert lost_share(stores(1.0, 1.0)) == 1.0
    assert lost_share(stores(0.0, 2.0)) == 0.0
    lonely = parse_problem(problem([{"id": "a"}, {"id": "b"}], {"kind": "edges", "edges": []}))
    assert lost_share(lonely) == 0.0


def test_edges15_follows_the_results():
    p = parse_problem(json.loads((FIXTURES / "edges15.json").read_text()))
    if RESULTS["edges"]["samples"]["edges15"] <= RESULTS["edges"]["max_lost"]:
        e = embed_problem(p)
        assert lost_pairs(e, p.edges) <= EDGES_MAX_LOST * len(p.edges)
    else:
        with pytest.raises(EmbeddingError, match="conflict pairs, more than"):
            embed_problem(p)


@pytest.mark.parametrize("name", ["franchises", "solar"])
def test_map_samples_are_refused_in_the_distance_form(name):
    # nearby towns and farms would sit closer than the floor as atoms, so the agent lists the conflict pairs instead
    with pytest.raises(EmbeddingError, match="closer than the"):
        embed_problem(parse_problem(sample_problems()[name]))


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_built_in_samples_place_at_the_floor(name):
    e = embed_problem(parse_problem(sample_problems()[name]))
    assert min_spacing(e) >= EMU_MIN_UM - 1e-9


def test_limits_match_the_sweep():
    assert EMU_MIN_UM == RESULTS["emu_min_um"] and EDGES_MAX_LOST == RESULTS["edges"]["max_lost"]
    assert quantum_runs.EMU_SV_MAX_ATOMS == RESULTS["emu_sv_max_atoms"]
    assert quantum_runs.EMU_MAX_ATOMS == RESULTS["emu_max_atoms"]
    for engine in ("emu-sv", "emu-mps"):
        assert quantum_runs.EXPECTED_S[engine] == tuple(RESULTS["expected_s"][engine])
    sparse = RESULTS["emu_mps_sparse"]
    assert quantum_runs.EMU_SPARSE_MAX_ATOMS == sparse["max_atoms"]
    assert quantum_runs.EMU_SPARSE_MAX_DEGREE == sparse["max_degree"]
    assert quantum_runs.EMU_SPARSE_EXPECTED_S == tuple(sparse["expected_s"])
    # the 30-pass downlink case that sets the sparse range is itself sparse enough, and was measured inside it
    downlink = parse_problem(sample_problems()["downlink30"])
    assert 2 * len(downlink.edges) / len(downlink.ids) <= sparse["max_degree"]
    assert len(downlink.ids) == sparse["downlink"]["atoms"] <= sparse["max_atoms"]
    lo, hi = sparse["expected_s"]
    assert lo <= sparse["downlink"]["seconds"] <= hi
