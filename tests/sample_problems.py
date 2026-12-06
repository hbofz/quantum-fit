"""The problem files an agent writes for the built-in samples that run quantum, built from the samples' own data."""
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from qfit.quantum.placement import Embedding, mismatched_pairs, parse_problem

SAMPLES = Path(__file__).resolve().parents[1] / "samples"
# The portfolio's prices are not in the repository; scripts/fetch_portfolio_prices.py downloads them.
PRICES = SAMPLES / "portfolio" / "daily_closes.csv"
NEEDS_PRICES = pytest.mark.skipif(not PRICES.exists(), reason="run scripts/fetch_portfolio_prices.py first")
# The samples that run quantum, as the parametrize lists name them.
SAMPLE_NAMES = ["downlink", "downlink30", pytest.param("portfolio", marks=NEEDS_PRICES), "franchises-edges",
                "solar-edges"]


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "old-samples"


def conflict_edges(passes: pd.DataFrame) -> list[list[str]]:
    """Two passes conflict when they share a station or a satellite and their windows overlap."""
    return [[a.pass_id, b.pass_id] for a, b in combinations(passes.itertuples(), 2)
            if (a.satellite == b.satellite or a.station == b.station)
            and a.start_utc < b.end_utc and b.start_utc < a.end_utc]


def _map_problem(name: str, objective: str, frame: pd.DataFrame, id_col: str, radius_km: float,
                 weight_col: str | None = None, label: str | None = None) -> dict:
    weight = (lambda r: {"weight": float(getattr(r, weight_col))}) if weight_col else (lambda r: {})
    return {"name": name, "objective": objective, **({"weight_label": label} if label else {}),
            "nodes": [{"id": str(getattr(r, id_col)), "label": str(getattr(r, id_col)), **weight(r),
                       "lat": r.lat, "lon": r.lon} for r in frame.itertuples()],
            "conflict": {"kind": "distance", "radius": radius_km}}


def edges_form(problem: dict) -> dict:
    """The same problem with its conflict pairs listed and no positions, as the agent writes it after the distance
    form is refused for atoms that would sit too close."""
    return {**problem, "nodes": [{k: v for k, v in n.items() if k not in ("lat", "lon")} for n in problem["nodes"]],
            "conflict": {"kind": "edges", "edges": [list(e) for e in parse_problem(problem).edges]}}


def franchise_problem(first: int | None = None) -> dict:
    towns = pd.read_csv(SAMPLES / "franchises" / "candidate_towns.csv").head(first)
    return edges_form(_map_problem("Midlands franchises", "Sign the most franchisees", towns, "town", 40))


def downlink_problem(passes: pd.DataFrame, weight=None) -> dict:
    return {"name": "Ground station passes", "objective": "Book the most contacts",
            "nodes": [{"id": p.pass_id, **({"weight": float(weight(p))} if weight else {})} for p in passes.itertuples()],
            "conflict": {"kind": "edges", "edges": conflict_edges(passes)}, **({"weight_label": "GB"} if weight else {})}


def portfolio_problem(risk_aversion: float = 0.5, threshold: float = 0.5) -> dict:
    closes = pd.read_csv(PRICES, index_col="date")
    returns = np.log(closes).diff().dropna()
    score = returns.mean() * 252 - risk_aversion / 2 * returns.var() * 252
    corr = returns.corr()
    return {"name": "Stock portfolio", "objective": "Best return for the risk taken", "weight_label": "risk-adjusted return",
            "nodes": [{"id": t, "weight": float(score[t])} for t in closes.columns if score[t] > 0],
            "conflict": {"kind": "edges", "edges": [[a, b] for a, b in combinations(closes.columns, 2)
                                                     if corr.loc[a, b] > threshold and score[a] > 0 and score[b] > 0]}}


def sample_problems() -> dict[str, dict]:
    towns = pd.read_csv(SAMPLES / "franchises" / "candidate_towns.csv")
    farms = pd.read_csv(SAMPLES / "solar" / "consented_solar_farms.csv")
    passes = pd.read_csv(SAMPLES / "downlink" / "passes.csv", parse_dates=["start_utc", "end_utc"])
    old = pd.read_csv(FIXTURES / "downlink-passes-30.csv", parse_dates=["start_utc", "end_utc"])
    franchises = _map_problem("Midlands franchises", "Sign the most franchisees", towns, "town", 40)
    solar = _map_problem("Buckinghamshire solar", "Add the most megawatts", farms, "repd_ref", 5, "capacity_mw", "MW")
    return {
        "franchises": franchises, "franchises-edges": edges_form(franchises),
        "solar": solar, "solar-edges": edges_form(solar),
        "downlink": downlink_problem(passes),
        # the earlier 30-pass sample, on which the emu-mps sparse range was measured
        "downlink30": downlink_problem(old, lambda p: p.data_gb * p.priority),
        **({"portfolio": portfolio_problem()} if PRICES.exists() else {}),
    }


def ceiling_case(lost: int) -> tuple[dict, Embedding]:
    """Twelve disjoint conflict pairs and a layout that loses the first `lost` of them: pair centres 13 µm apart on a
    4 by 3 grid, a kept pair's atoms 5 µm apart (inside the blockade) and a lost pair's 7 µm apart (beyond it)."""
    ids = [f"p{k}{side}" for k in range(12) for side in "ab"]
    edges = [[f"p{k}a", f"p{k}b"] for k in range(12)]
    coords = {}
    for k in range(12):
        cx, cy = 13.0 * (k % 4 - 1.5), 13.0 * (k // 4 - 1)
        half = (7.0 if k < lost else 5.0) / 2
        coords[f"p{k}a"], coords[f"p{k}b"] = (cx - half, cy), (cx + half, cy)
    problem = {"name": "Pairs", "objective": "Pick one of each pair", "nodes": [{"id": i} for i in ids],
               "conflict": {"kind": "edges", "edges": edges}}
    pairs = [tuple(e) for e in edges]
    return problem, Embedding(ids, coords, "spring", mismatched_pairs(coords, pairs))
