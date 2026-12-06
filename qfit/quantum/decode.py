"""Turn measured bitstring counts into the best weighted independent set.

The device samples unweighted, so traffic weights are applied here, classically.
"""
import math
import random
from dataclasses import dataclass

from qfit.model import Instance


@dataclass(frozen=True)
class Sample:
    nodes: frozenset[str]
    weight: float
    count: int  # shots that decode, after repair, to this set
    feasible_shots: int  # shots whose raw bitstring was already independent
    total_shots: int
    repaired: bool  # True when no shot produced this set without repair


def decode_bits(bitstring: str, qubit_ids: list[str]) -> list[str]:
    """Bit i belongs to the i-th qubit in register insertion order."""
    if len(bitstring) != len(qubit_ids):
        raise ValueError(f"bitstring has length {len(bitstring)}, register has {len(qubit_ids)} qubits")
    if not set(bitstring) <= {"0", "1"}:
        raise ValueError(f"bitstring {bitstring!r} has characters other than 0 and 1")
    return [q for b, q in zip(bitstring, qubit_ids) if b == "1"]


def _repair(inst: Instance, nodes: set[str]) -> set[str]:
    """Drop the lowest-weight conflicting node (larger id first on ties) until independent."""
    nodes = set(nodes)
    while True:
        sub = inst.graph.subgraph(nodes)
        involved = [n for n in sub if sub.degree(n)]
        if not involved:
            return nodes
        # min() keeps the first of equal weights, so scanning ids descending drops the larger id
        nodes.remove(min(sorted(involved, reverse=True), key=inst.weights.__getitem__))


def best_sample(inst: Instance, qubit_ids: list[str], counts: dict[str, int]) -> Sample:
    if not counts:
        raise ValueError("no measured samples")
    tally: dict[frozenset[str], int] = {}
    raw_hit: set[frozenset[str]] = set()
    feasible = 0
    for bits, n in counts.items():
        raw = set(decode_bits(bits, qubit_ids))
        fixed = frozenset(_repair(inst, raw))
        tally[fixed] = tally.get(fixed, 0) + n
        if fixed == raw:
            feasible += n
            raw_hit.add(fixed)
    weight = {s: math.fsum(inst.weights[x] for x in s) for s in tally}
    best = min(tally, key=lambda s: (-weight[s], -tally[s], sorted(s)))
    return Sample(best, weight[best], tally[best], feasible, sum(counts.values()), best not in raw_hit)


def random_control(inst: Instance, qubit_ids: list[str], counts: dict[str, int], shots: int = 500,
                   seed: int = 0) -> dict:
    """Random bitstrings at the measured excitation density, through the same repair, as a baseline."""
    total = sum(counts.values())
    density = sum(bits.count("1") * n for bits, n in counts.items()) / (total * len(qubit_ids)) if qubit_ids else 0.0
    rng = random.Random(seed)
    weights = [math.fsum(inst.weights[x] for x in _repair(inst, {q for q in qubit_ids if rng.random() < density}))
               for _ in range(shots)]
    return {"shots": shots, "seed": seed, "density": density, "mean": math.fsum(weights) / shots, "max": max(weights)}
