"""Conflict problems as neutral-atom registers: the problem file, embedding, sequences and local emulation.

Run as `python -m qfit.quantum.placement sample <runs>` it reads a sequence's abstract representation on stdin
and prints the sampled counts as JSON, so a long exact solve runs outside the server's interpreter.
"""
import dataclasses
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import combinations
from math import dist, hypot
from pathlib import Path

import networkx as nx
import numpy as np
from pulser import InterpolatedWaveform, Pulse, Register, Sequence
from pulser.devices import MockDevice
from pulser.waveforms import RampWaveform

from qfit.geo import to_local_km
from qfit.model import Instance, Site
from qfit.quantum.decode import Sample, _repair, decode_bits
from qfit.quantum.emulator import CountsCache, JobResult
from qfit.quantum.register import BLOCKADE_UM, DELTA, DEVICE, DURATION_NS, OMEGA, EmbeddingError

MAX_NODES = 200
# An atom with detuning-map weight eps ends the pulse at DELTA[-1] - eps * DMM_DEPTH (rad/µs). Deeper maps push light
# atoms out even when nothing blocks them, so this is the shallowest depth that reliably picks the heavy vertex.
DMM_DEPTH = 35.0
WEIGHTED_DEVICE = dataclasses.replace(DEVICE, dmm_objects=MockDevice.dmm_objects)  # AnalogDevice has no DMM
LOCAL_TIMEOUT_S = 600  # a safety net; the backend choice keeps local runs to about a minute
ROOT = Path(__file__).resolve().parents[2]
# One exact solve at a time for the whole site: each one takes a full core and up to a few hundred MB, and the server
# also runs the web app and the workspace containers. A run waiting for the slot stays queued and reports WAITING once.
LOCAL_SLOT = threading.BoundedSemaphore(1)
RUNNER = Path(__file__).with_name("emu_runner.py")
EMU_SETTINGS = {"emu-sv": {"dt": 10}, "emu-mps": {"max_bond_dim": 32, "precision": 1e-4, "dt": 20}}
EMU_KIND = {"emu-sv": "sv", "emu-mps": "mps"}
EMU_VENV = Path.home() / ".local/share/qfit/emu-venv"  # built by deploy/make-emu-venv.sh
EMU_THREADS = 3  # on a four-core server, leaves one core for the web app and the workspace containers
EMU_TIMEOUT_S = 900
SLOW_STOP = "{label} was stopped after {s:g} seconds, three times as long as a run of this size usually takes."
# Peak memory measured on this server was 381 MB for emu-sv and 447 MB for emu-mps; these leave a margin.
EMU_MEMORY_BYTES = {"emu-sv": 600 * 1024**2, "emu-mps": 700 * 1024**2}
MEMORY_FLOOR_BYTES = 1536 * 1024**2  # what must stay free on the machine for everything else when a run starts
UNIT_MARGIN_BYTES = 256 * 1024**2  # what a run needs under the server process's cgroup memory limit beyond its estimate

WEIGHTED_LOCAL = ("The weights were applied through local detuning, which the emulator supports and no current Pasqal "
                  "QPU offers.")
WEIGHTED_AFTER = ("The emulator sampled the problem without weights; the weights were applied afterwards on a "
                  "classical computer.")
UNWEIGHTED = "The run used one global pulse, as current Pasqal hardware does."
APPROXIMATE = ("The run used Pasqal's emu-mps emulator, which approximates the quantum state; small differences from "
               "an exact run are expected.")
LOW_MEMORY = ("There is too little free memory on this server to start the emulator right now, so the run was not "
              "started. Try again in a few minutes.")
OUT_OF_MEMORY = "Pasqal's {engine} emulator was stopped because the server ran short of memory."
# Copied from emu_sweep_results.json: the closest two atoms Pasqal's emulators converge on reliably, and the largest
# share of an edges problem's conflict pairs a layout at that floor may lose before the run stops being the person's
# problem.
EMU_MIN_UM = 3.25
EDGES_MAX_LOST = 0.25
TOO_CLOSE = ("{a} and {b} would sit {d:.1f} µm apart as atoms, closer than the {floor:g} µm that Pasqal's emulators "
             "handle reliably. The edges form, which lists the conflict pairs, may place the problem when its "
             "conflicts are sparse")
EDGES_LOST = ("placing it would lose {lost} of its {total} conflict pairs, more than {share}, so the run would no "
              "longer be the person's problem")
EMBEDDED = ("The conflict graph is not a unit-disk graph: {n} pairs disagree with the blockade, so this is an embedded "
            "run, not a native one.")


@dataclass
class Problem:
    name: str
    objective: str
    ids: list[str]
    labels: dict[str, str]
    weights: dict[str, float] | None
    coords: dict[str, tuple[float, float]] | None  # (x, y), or (lat, lon) when geographic
    geographic: bool
    radius: float | None
    edges: list[tuple[str, str]]
    weight_label: str | None = None  # what the weights measure, such as "weekly pallets"


@dataclass
class Embedding:
    qubit_ids: list[str]
    coords_um: dict[str, tuple[float, float]]
    method: str  # "geometric" or "spring"
    mismatched: list[tuple[str, str]]  # pairs where blockade and the conflict edges disagree

    @property
    def mismatches(self) -> int:
        return len(self.mismatched)


def _number(value, field: str, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field}: must be a number.")
    if positive and value <= 0:
        raise ValueError(f"{field}: must be greater than zero.")
    return float(value)


def _text(d: dict, key: str) -> str:
    if not isinstance(d.get(key), str) or not d[key].strip():
        raise ValueError(f"{key}: must be a non-empty string.")
    return d[key]


def parse_problem(d: dict) -> Problem:
    """Check a problem file; each error starts with the first bad field."""
    if not isinstance(d, dict):
        raise ValueError("problem: must be a JSON object.")
    name, objective = _text(d, "name"), _text(d, "objective")
    nodes, conflict = d.get("nodes"), d.get("conflict")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("nodes: must be a non-empty list.")
    if len(nodes) > MAX_NODES:
        raise ValueError(f"nodes: {len(nodes)} nodes is more than the {MAX_NODES} allowed.")
    if not isinstance(conflict, dict) or conflict.get("kind") not in ("distance", "edges"):
        raise ValueError('conflict.kind: must be "distance" or "edges".')

    ids, labels, weights, coords, kinds = [], {}, {}, {}, set()
    for i, n in enumerate(nodes):
        at = f"nodes[{i}]"
        if not isinstance(n, dict):
            raise ValueError(f"{at}: must be an object.")
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            raise ValueError(f"{at}.id: must be a non-empty string.")
        if nid in labels:
            raise ValueError(f"{at}.id: {nid!r} is used twice.")
        label = n.get("label", nid)
        if not isinstance(label, str):
            raise ValueError(f"{at}.label: must be a string.")
        ids.append(nid)
        labels[nid] = label or nid
        if i == 0:
            weighted = "weight" in n
        if ("weight" in n) != weighted:
            raise ValueError(f"{at}.weight: give a weight on every node or on none.")
        if "weight" in n:
            weights[nid] = _number(n["weight"], f"{at}.weight", positive=True)
        kind = "xy" if "x" in n or "y" in n else "geo" if "lat" in n or "lon" in n else None
        if kind and ("x" in n or "y" in n) and ("lat" in n or "lon" in n):
            raise ValueError(f"{at}: give x and y, or lat and lon, not both.")
        kinds.add(kind)
        if len(kinds) > 1:
            raise ValueError(f"{at}: every node needs the same kind of coordinates, x and y or lat and lon.")
        if kind:
            a, b = ("x", "y") if kind == "xy" else ("lat", "lon")
            coords[nid] = (_number(n.get(a), f"{at}.{a}"), _number(n.get(b), f"{at}.{b}"))
    geographic = kinds == {"geo"}

    if conflict["kind"] == "distance":
        if not coords:
            raise ValueError("nodes[0]: a distance conflict needs x and y, or lat and lon, on every node.")
        radius = _number(conflict.get("radius"), "conflict.radius", positive=True)
        # Geographic conflicts are measured in the same projection the atoms are placed from, so the register and
        # the conflict graph agree exactly and a radius problem stays a unit-disk graph.
        plane = dict(zip(ids, _plane(ids, coords, geographic)))
        edges = [(a, b) for a, b in combinations(ids, 2) if dist(plane[a], plane[b]) < radius]
    else:
        radius, edges, seen = None, [], set()
        raw = conflict.get("edges")
        if not isinstance(raw, list):
            raise ValueError("conflict.edges: must be a list of [id, id] pairs.")
        for i, e in enumerate(raw):
            if not (isinstance(e, list) and len(e) == 2 and all(isinstance(x, str) and x in labels for x in e)):
                raise ValueError(f"conflict.edges[{i}]: must be a pair of node ids from nodes.")
            if e[0] == e[1]:
                raise ValueError(f"conflict.edges[{i}]: joins {e[0]!r} to itself.")
            if frozenset(e) not in seen:
                seen.add(frozenset(e))
                edges.append((e[0], e[1]))
    weight_label = d.get("weight_label")
    if weight_label is not None and not isinstance(weight_label, str):
        raise ValueError("weight_label: must be a string.")
    return Problem(name, objective, ids, labels, weights or None, coords or None, geographic, radius, edges,
                   (weight_label or "").strip() or None)


def _plane(ids: list[str], coords: dict[str, tuple[float, float]], geographic: bool) -> list[tuple[float, float]]:
    """Planar coordinates in order of ids; latitude and longitude are projected to km about their centroid."""
    xy = [coords[i] for i in ids]
    if not geographic:
        return xy
    n = len(xy)
    return to_local_km(xy, (sum(c[0] for c in xy) / n, sum(c[1] for c in xy) / n))


def _infeasible(coords: dict[str, tuple[float, float]], labels: dict[str, str],
                floor_um: float = EMU_MIN_UM) -> str | None:
    """Why the register breaks the emulators' spacing floor or the device's radius limit, naming the atoms, or None."""
    if len(coords) > 1:
        a, b = min(combinations(coords, 2), key=lambda pair: dist(coords[pair[0]], coords[pair[1]]))
        d = dist(coords[a], coords[b])
        if d < floor_um - 1e-9:
            return TOO_CLOSE.format(a=labels[a], b=labels[b], d=d, floor=floor_um)
    for i, c in coords.items():
        r = hypot(*c)
        if r > DEVICE.max_radial_distance:
            return f"{labels[i]} is {r:.1f} µm from the centre, beyond the {DEVICE.max_radial_distance} µm limit"
    return None


def _placed(ids: list[str], xy, scale: float) -> dict[str, tuple[float, float]]:
    xy = np.asarray(xy, dtype=float)
    xy = (xy - xy.mean(axis=0)) * scale
    return {i: (float(x), float(y)) for i, (x, y) in zip(ids, xy)}


def min_spacing(e: Embedding) -> float:
    """The distance in µm between the closest two atoms, or infinity for a single atom."""
    return min((dist(a, b) for a, b in combinations(e.coords_um.values(), 2)), default=math.inf)


def retry_dt(min_um: float, reliable_um: float) -> int | None:
    """The smaller emu-sv step (ns) for a register whose closest pair is min_um, when dt 10 converges reliably from
    reliable_um: the step shrinks as the closest pair's interaction grows, as 1/r^6. None when it is 10 or more."""
    dt = max(1, math.floor(10 * (min_um / reliable_um) ** 6))
    return dt if dt < 10 else None


def mismatched_pairs(coords: dict[str, tuple[float, float]], edges: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Pairs where blockade (distance < BLOCKADE_UM) and the conflict edges disagree, in combinations order."""
    conflict = {frozenset(e) for e in edges}
    return [(a, b) for a, b in combinations(coords, 2)
            if (dist(coords[a], coords[b]) < BLOCKADE_UM) != (frozenset((a, b)) in conflict)]


def lost_pairs(e: Embedding, edges: list[tuple[str, str]]) -> int:
    """Conflict pairs whose atoms sit at or beyond the blockade radius, so the run would not see the conflict."""
    return sum(dist(e.coords_um[a], e.coords_um[b]) >= BLOCKADE_UM for a, b in edges)


def _threshold_layout(graph: nx.Graph, ids: list[str], conflict: set, seed: int) -> np.ndarray:
    """A spring layout, scaled so the threshold that best separates conflict pairs from the rest is the blockade
    radius."""
    pos = nx.spring_layout(graph, seed=seed)
    xy = np.array([pos[i] for i in ids])
    if len(ids) == 1:
        return xy - xy.mean(axis=0)
    pairs = list(combinations(ids, 2))
    d = np.linalg.norm(xy[:, None] - xy[None], axis=-1)[np.triu_indices(len(ids), 1)]  # in pairs order
    order = np.argsort(d, kind="stable")
    d, is_edge = d[order], np.array([frozenset(pairs[k]) in conflict for k in order])
    # With the k closest pairs inside the blockade: non-edges among them plus edges beyond them.
    inside_wrong = np.concatenate(([0], np.cumsum(~is_edge)))
    outside_wrong = is_edge.sum() - np.concatenate(([0], np.cumsum(is_edge)))
    wrong = inside_wrong + outside_wrong
    k_ok = np.ones(len(d) + 1, dtype=bool)
    k_ok[1:-1] = d[:-1] < d[1:]  # a threshold must fall between distinct distances
    # The end thresholds sit 20% beyond the extreme distances, a guess that leaves some margin
    thresholds = np.concatenate(([d[0] * 0.8], (d[:-1] + d[1:]) / 2, [d[-1] * 1.25]))
    k = int(np.flatnonzero(k_ok)[np.argmin(wrong[k_ok])])  # first minimum: smallest threshold, widest spacing
    return (xy - xy.mean(axis=0)) * (BLOCKADE_UM / thresholds[k])


# These are the layout's tuning knobs. Conflict pairs are pulled inside PULL x the blockade radius and other
# pairs pushed beyond PUSH x it; a pull counts PULL_WEIGHT times, since a lost conflict costs more than an extra
# blockaded pair (with equal weights a hub's leaves push one another out of its blockade). Pairs under the floor are
# pushed apart FLOOR_WEIGHT times as hard, and each move is STEP of its violation. Tune them against the samples' lost
# shares if a dense real problem places badly.
PULL, PUSH, PULL_WEIGHT, FLOOR_WEIGHT, STEP = 0.92, 1.08, 4.0, 4.0, 0.1
RELAX_ROUNDS, PROJECT_PASSES = 400, 200


def _apart(xy: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """Each pair's distance and unit vector from i to j; coincident atoms get a random direction."""
    diff = xy[None] - xy[:, None]
    d = np.linalg.norm(diff, axis=-1)
    flat = d < 1e-12
    if flat[np.triu_indices(len(xy), 1)].any():
        up = np.triu(rng.uniform(0, 2 * np.pi, d.shape), 1)
        angle = up + (up.T + np.pi) * np.tri(len(xy), k=-1)  # j to i points opposite to i to j
        diff = np.where(flat[..., None], np.stack([np.cos(angle), np.sin(angle)], -1), diff)
        d = np.where(flat, 0.0, d)
    unit = diff / np.maximum(np.linalg.norm(diff, axis=-1), 1e-12)[..., None]
    return d, unit


def _move(force: np.ndarray, unit: np.ndarray) -> np.ndarray:
    """Displacements from a symmetric matrix of pair changes (positive pushes apart), half to each atom."""
    np.fill_diagonal(force, 0.0)
    return -0.5 * np.einsum("ij,ijk->ik", force, unit)


def _best_layout(p: Problem, seeds: int, floor_um: float = EMU_MIN_UM,
                 why: list[str] | None = None) -> Embedding | None:
    """The spring layout, over seeds, that keeps every pair at least floor_um apart and loses the fewest conflict
    pairs, then has the fewest mismatches; None when no seed placed (why, when given, collects each seed's reason)."""
    graph = nx.Graph()
    graph.add_nodes_from(p.ids)
    graph.add_edges_from(p.edges)
    conflict = {frozenset(e) for e in p.edges}
    n = len(p.ids)
    index = {i: k for k, i in enumerate(p.ids)}
    is_edge = np.zeros((n, n), dtype=bool)
    for a, b in p.edges:
        is_edge[index[a], index[b]] = is_edge[index[b], index[a]] = True
    best, best_key = None, None
    for seed in range(seeds):
        rng = np.random.default_rng(seed)
        xy = _threshold_layout(graph, p.ids, conflict, seed)
        if n > 1:
            for _ in range(RELAX_ROUNDS):
                d, unit = _apart(xy, rng)
                force = np.where(is_edge, -PULL_WEIGHT * np.maximum(d - PULL * BLOCKADE_UM, 0),
                                 np.maximum(PUSH * BLOCKADE_UM - d, 0))
                force += FLOOR_WEIGHT * np.maximum(floor_um - d, 0)
                np.fill_diagonal(force, 0.0)
                if not force.any():
                    break
                xy = xy + _move(STEP * force, unit)
            for _ in range(PROJECT_PASSES):
                d, unit = _apart(xy, rng)
                under = np.maximum(floor_um - d, 0)
                np.fill_diagonal(under, 0.0)
                if not under.any():
                    break
                xy = xy + _move(under + 1e-6 * (under > 0), unit)
                xy -= xy.mean(axis=0)
        coords = {i: (float(x), float(y)) for i, (x, y) in zip(p.ids, xy)}
        if reason := _infeasible(coords, p.labels, floor_um):
            if why is not None:
                why.append(reason)
            continue
        found = Embedding(list(p.ids), coords, "spring", mismatched_pairs(coords, p.edges))
        key = (lost_pairs(found, p.edges), found.mismatches)
        if best_key is None or key < best_key:
            best, best_key = found, key
    return best


def _share(x: float) -> str:
    return "a quarter" if x == 0.25 else f"{round(x * 100)} percent"


def lost_share(p: Problem, seeds: int = 8, floor_um: float = EMU_MIN_UM) -> float:
    """The share of conflict pairs the best layout at the floor loses: for an edges problem, 0.0 without edges and 1.0
    when no seed placed; for a distance problem, 0.0 when it places and 1.0 when it is refused. Never raises."""
    if p.radius is not None:
        coords = _placed(p.ids, _plane(p.ids, p.coords, p.geographic), BLOCKADE_UM / p.radius)
        return 1.0 if _infeasible(coords, p.labels, floor_um) else 0.0
    if not p.edges:
        return 0.0
    e = _best_layout(p, seeds, floor_um)
    return 1.0 if e is None else lost_pairs(e, p.edges) / len(p.edges)


def _spring(p: Problem, seeds: int) -> Embedding:
    why: list[str] = []
    best = _best_layout(p, seeds, why=why)
    if best is None:
        raise EmbeddingError(why[-1] if why else "the problem has no nodes")
    lost = lost_pairs(best, p.edges)
    if lost > EDGES_MAX_LOST * len(p.edges):
        raise EmbeddingError(EDGES_LOST.format(lost=lost, total=len(p.edges), share=_share(EDGES_MAX_LOST)))
    return best


def embed_problem(p: Problem, seeds: int = 8) -> Embedding:
    """Geometric when the conflict is a distance (the radius becomes the blockade radius), else a spring layout."""
    if p.radius is None:
        return _spring(p, seeds)
    coords = _placed(p.ids, _plane(p.ids, p.coords, p.geographic), BLOCKADE_UM / p.radius)
    if reason := _infeasible(coords, p.labels):
        raise EmbeddingError(reason)
    return Embedding(list(p.ids), coords, "geometric", mismatched_pairs(coords, p.edges))


def detuning_weights(e: Embedding, weights: dict[str, float]) -> dict[str, float]:
    """Each qubit's share of the local detuning: 0 for the heaviest item, nearer 1 for lighter ones."""
    top = max(weights.values())
    return {i: 1 - weights[i] / top for i in e.qubit_ids}


def build_sequence(e: Embedding, weights: dict[str, float] | None) -> Sequence:
    """One global pulse; with weights, a detuning map pushes lighter items away from selection."""
    reg = Register.from_coordinates([e.coords_um[i] for i in e.qubit_ids], center=False, labels=e.qubit_ids)
    seq = Sequence(reg, WEIGHTED_DEVICE if weights else DEVICE)
    seq.declare_channel("rydberg_global", "rydberg_global")
    if weights:
        seq.config_detuning_map(reg.define_detuning_map(detuning_weights(e, weights)), "dmm_0")
    seq.add(Pulse(InterpolatedWaveform(DURATION_NS, OMEGA), InterpolatedWaveform(DURATION_NS, DELTA), 0),
            "rydberg_global")
    if weights:
        seq.add_dmm_detuning(RampWaveform(DURATION_NS, 0, -DMM_DEPTH), "dmm_0")
    return seq


def instance_of(p: Problem) -> Instance:
    sites = [Site(i, p.labels[i], *(p.coords[i] if p.geographic else (0.0, 0.0))) for i in p.ids]
    graph = nx.Graph()
    graph.add_nodes_from(p.ids)
    graph.add_edges_from(p.edges)
    return Instance(sites, dict(p.weights or {i: 1.0 for i in p.ids}), graph)


def repaired_sets(inst: Instance, qubit_ids: list[str], counts: dict[str, int], top: int | None = 20) -> list[dict]:
    """The most frequent independent sets after repair, each with how many shots gave it: count in all, raw_count as
    measured (already independent) and repaired_count only after repair removed conflicting items."""
    raw: dict[frozenset[str], int] = {}
    fixed: dict[frozenset[str], int] = {}
    for bits, n in counts.items():
        measured = set(decode_bits(bits, qubit_ids))
        s = frozenset(_repair(inst, measured))
        tally = raw if s == measured else fixed
        tally[s] = tally.get(s, 0) + n
    rows = [{"nodes": sorted(s), "count": raw.get(s, 0) + fixed.get(s, 0), "raw_count": raw.get(s, 0),
             "repaired_count": fixed.get(s, 0), "weight": math.fsum(inst.weights[x] for x in s)}
            for s in raw.keys() | fixed.keys()]
    rows.sort(key=lambda r: (-r["count"], -r["weight"], r["nodes"]))
    return rows[:top]


def run_record(p: Problem, e: Embedding, inst: Instance, weights_used: bool, counts: dict[str, int], best: Sample,
               control: dict) -> dict:
    """What the run was, for drawing: the items as atoms, the conflicts, the register, the pulse and one row per
    measured bitstring in counts, each repaired and scored exactly as best_sample does."""
    q = e.qubit_ids
    rows = []
    for bits, n in counts.items():
        chosen = decode_bits(bits, q)
        kept = _repair(inst, set(chosen))
        items = [i for i in chosen if i in kept]
        rows.append({"bits": bits, "count": n, "chosen": chosen, "kept": len(items) == len(chosen),
                     "closed": [i for i in chosen if i not in kept], "items": items,
                     "score": math.fsum(inst.weights[i] for i in items)})
    plane = dict(zip(p.ids, _plane(p.ids, p.coords, p.geographic))) if p.coords else None
    edges = {frozenset(pair) for pair in p.edges}
    mismatched = []
    for a, b in e.mismatched:
        d_um = dist(e.coords_um[a], e.coords_um[b])
        mismatched.append({"a": a, "b": b, "conflict": frozenset((a, b)) in edges, "blockaded": d_um < BLOCKADE_UM,
                           "distance": dist(plane[a], plane[b]) if plane else None, "distance_um": d_um})
    scaled = e.method == "geometric"
    local = detuning_weights(e, p.weights) if weights_used else None
    return {
        "items": [{"atom": k, "id": i, "label": p.labels[i], "weight": p.weights[i] if p.weights else None}
                  for k, i in enumerate(q)],
        "weight_label": p.weight_label,
        "conflicts": {"pairs": [list(pair) for pair in p.edges], "radius": p.radius, "geographic": p.geographic,
                      "coords": {i: list(p.coords[i]) for i in p.ids} if p.coords else None},
        "register": {"atoms_um": [[round(c, 3) for c in e.coords_um[i]] for i in q], "method": e.method,
                     "blockade_um": BLOCKADE_UM, "scale_um_per_unit": BLOCKADE_UM / p.radius if scaled else None,
                     "unit": "km" if scaled and p.geographic else None, "mismatched": mismatched},
        "pulse": {"duration_ns": DURATION_NS, "amplitude": list(OMEGA), "detuning": list(DELTA),
                  "local_depth": DMM_DEPTH if weights_used else None,
                  "local_weights": [local[i] for i in q] if weights_used else None},
        "readings": {"rows": rows, "shots": best.total_shots, "feasible": best.feasible_shots,
                     "best": {"items": [i for i in q if i in best.nodes], "score": best.weight, "count": best.count},
                     "random_best": control["max"], "random_shots": control["shots"]},
    }


def memory_available() -> int:
    """MemAvailable from /proc/meminfo, in bytes."""
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("/proc/meminfo has no MemAvailable line.")


def cgroup_headroom(root: Path = Path("/sys/fs/cgroup"), cgroup_file: Path = Path("/proc/self/cgroup")) -> int | None:
    """How far this process's cgroup v2 is below its memory.max, not counting reclaimable page cache (inactive_file),
    or None when it has no limit or it cannot be read."""
    try:
        path = next(line[3:] for line in cgroup_file.read_text().splitlines() if line.startswith("0::"))
        folder = root / path.strip().lstrip("/")
        limit = (folder / "memory.max").read_text().strip()
        if limit == "max":
            return None
        stat = dict(line.split() for line in (folder / "memory.stat").read_text().splitlines())
        used = int((folder / "memory.current").read_text()) - int(stat["inactive_file"])
        return int(limit) - used
    except (OSError, ValueError, KeyError, StopIteration):
        return None


def free_memory() -> tuple[int, int | None]:
    """MemAvailable on the machine, and this unit's headroom under its MemoryMax (None when it has no limit)."""
    return memory_available(), cgroup_headroom()


class LocalEmulator:
    """QuTiP exact emulation in a niced subprocess, with the cloud Emulator's call shape and cache."""

    emulator = "QUTIP"
    label = "The local exact emulator"
    settings: dict | None = None

    def __init__(self, runs: int, cache: CountsCache | None, timeout_s: float | None = None):
        self.runs, self.cache = runs, cache
        self.timeout_s = timeout_s  # None stops a run only at the engine's ceiling
        self.nice: int | None = None  # the niceness the last subprocess reported
        self.version: str | None = None  # the emulator version the last subprocess reported, when it gives one

    def _ceiling(self) -> float:
        return LOCAL_TIMEOUT_S

    def _argv(self) -> list[str]:
        return ["nice", "-n", "10", sys.executable, "-m", "qfit.quantum.placement", "sample", str(self.runs)]

    def _request(self, seq: Sequence) -> str:
        return seq.to_abstract_repr()

    def _env(self) -> dict | None:
        return None

    def _before_launch(self) -> None:
        pass

    def _error(self, returncode: int, detail: str) -> str:
        return f"{self.label} stopped with an error ({detail})."

    def key(self, seq: Sequence) -> str:
        return hashlib.sha256(f"{self.emulator}|{self.runs}|{seq.to_abstract_repr()}".encode()).hexdigest()

    def run(self, seq: Sequence, on_status: Callable[[str, float], None] | None = None,
            stop: threading.Event | None = None) -> JobResult:
        stop = stop or threading.Event()
        key = self.key(seq)
        row = self.cache.get(key) if self.cache is not None else None
        if row is not None:
            return JobResult(row["counts"], row["batch_id"], key, True, row.get("queued_s"), row.get("ran_s"))
        waited = time.monotonic()
        if not LOCAL_SLOT.acquire(blocking=False):
            if on_status:
                on_status("WAITING", 0.0)
            while not LOCAL_SLOT.acquire(timeout=0.2):
                if stop.is_set():
                    raise RuntimeError("The run was stopped before it started.")
        try:
            return self._solve(seq, key, on_status, stop, time.monotonic() - waited)
        finally:
            LOCAL_SLOT.release()

    def _solve(self, seq: Sequence, key: str, on_status: Callable[[str, float], None] | None,
               stop: threading.Event, queued_s: float) -> JobResult:
        if stop.is_set():
            raise RuntimeError("The run was stopped before it started.")
        self._before_launch()
        if on_status:
            on_status("RUNNING", 0.0)
        request = self._request(seq)
        ceiling = self._ceiling()
        limit = ceiling if self.timeout_s is None else self.timeout_s
        t0 = time.monotonic()
        # Its own session, so a kill reaches anything the emulator started as well.
        proc = subprocess.Popen(self._argv(), cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=self._env(), start_new_session=True)
        out: list = []
        waiter = threading.Thread(target=lambda: out.append(proc.communicate(request)), daemon=True)
        waiter.start()
        while waiter.is_alive():
            waiter.join(0.2)
            if waiter.is_alive() and (stop.is_set() or time.monotonic() - t0 > limit):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:  # it finished just now
                    pass
                waiter.join()
                if stop.is_set():
                    raise RuntimeError("The local run was stopped.")
                if limit < ceiling:
                    raise TimeoutError(SLOW_STOP.format(label=self.label, s=limit))
                raise TimeoutError(f"{self.label} did not finish within {limit} seconds.")
        ran_s = time.monotonic() - t0
        stdout, stderr = out[0]
        if proc.returncode != 0:
            last = (stderr.strip().splitlines() or ["no details"])[-1]
            raise RuntimeError(self._error(proc.returncode, last))
        try:  # the reply is the last line; anything printed before it is the emulator's own logging
            reply = json.loads(stdout.strip().splitlines()[-1])
            counts = reply["counts"]
        except (IndexError, ValueError, TypeError, KeyError):
            raise RuntimeError(f"{self.label} returned no result.") from None
        self.nice, self.version = reply.get("nice"), reply.get("emulator")
        res = JobResult(counts, f"local-{key[:12]}", key, False, queued_s, ran_s)
        if self.cache is not None:
            row = {"counts": res.counts, "batch_id": res.batch_id, "atoms": len(seq.register.qubit_ids),
                   "emulator": self.emulator, "runs": self.runs, "queued_s": queued_s, "ran_s": ran_s}
            if self.settings is not None:
                row["settings"] = self.settings
            if self.version is not None:
                row["version"] = self.version
            self.cache.put(key, row)
        return res


class PasqalEmulator(LocalEmulator):
    """Pasqal's emu-sv or emu-mps, run by emu_runner.py under the emulators' own Python environment."""

    def __init__(self, engine: str, runs: int, cache: CountsCache | None, python: str, runner: Path = RUNNER,
                 memory: Callable[[], tuple[int, int | None]] = free_memory, timeout_s: float | None = None):
        super().__init__(runs, cache, timeout_s)
        self.emulator, self.settings = engine, EMU_SETTINGS[engine]
        self.label = f"Pasqal's {engine} emulator"
        self.python, self.runner, self.memory = python, runner, memory

    def _ceiling(self) -> float:
        return EMU_TIMEOUT_S

    def key(self, seq: Sequence) -> str:
        settings = json.dumps(self.settings, sort_keys=True)
        return hashlib.sha256(f"{self.emulator}|{settings}|{self.runs}|{seq.to_abstract_repr()}".encode()).hexdigest()

    def _argv(self) -> list[str]:
        return ["nice", "-n", "10", self.python, "-I", str(self.runner)]

    def _request(self, seq: Sequence) -> str:
        return json.dumps({"sequence": seq.to_abstract_repr(), "emulator": EMU_KIND[self.emulator], "shots": self.runs,
                           **self.settings})

    def _env(self) -> dict | None:
        threads = str(EMU_THREADS)
        return {**os.environ, "OMP_NUM_THREADS": threads, "MKL_NUM_THREADS": threads, "OPENBLAS_NUM_THREADS": threads}

    def _before_launch(self) -> None:
        # The floor protects the rest of the machine; inside the unit the run only needs room for itself.
        available, headroom = self.memory()
        need = EMU_MEMORY_BYTES[self.emulator]
        if available < MEMORY_FLOOR_BYTES + need or (headroom is not None and headroom < need + UNIT_MARGIN_BYTES):
            raise RuntimeError(LOW_MEMORY)

    def _error(self, returncode: int, detail: str) -> str:
        # The host kills only on a timeout or a stop, which never reach here, so a SIGKILL came from the OOM killer.
        if returncode == -signal.SIGKILL:
            return OUT_OF_MEMORY.format(engine=self.emulator)
        return super()._error(returncode, detail)


def emu_python(environ: Mapping[str, str] = os.environ, default: Path = EMU_VENV / "bin" / "python") -> str | None:
    """The Python of Pasqal's emulator environment, from QFIT_EMU_PYTHON or else the default location, or None
    when there is no finished environment, which leaves local runs on QuTiP."""
    def built(python: Path) -> bool:
        return python.is_file() and os.access(python, os.X_OK) and (python.parent.parent / ".qfit-ok").is_file()

    if python := environ.get("QFIT_EMU_PYTHON"):
        if built(Path(python)):
            return python
        print("warning: QFIT_EMU_PYTHON is not the Python of a finished emulator environment "
              "(deploy/make-emu-venv.sh); local runs use QuTiP.", file=sys.stderr)
        return None
    return str(default) if built(default) else None


def _sample(runs: int) -> None:
    from pulser_simulation import QutipEmulator

    seq = Sequence.from_abstract_repr(sys.stdin.read())
    counts = QutipEmulator.from_sequence(seq).run().sample_final_state(N_samples=runs)
    print(json.dumps({"counts": {k: int(v) for k, v in counts.items()}, "nice": os.nice(0)}))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "sample":
        sys.exit("usage: python -m qfit.quantum.placement sample <runs>")
    _sample(int(sys.argv[2]))
