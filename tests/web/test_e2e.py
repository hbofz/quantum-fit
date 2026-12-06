import json
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import pytest
from conftest import INIT, StubClient, clean_env, result
from fastapi.testclient import TestClient

from qfit.agent import container
from qfit.agent import orchestrator
from qfit.agent.container import instance_label
from qfit.quantum.placement import WEIGHTED_LOCAL, embed_problem, parse_problem
from qfit.web import contract
from qfit.web import routes
from qfit.web.app import create_app
from qfit.web.routes import WorkspaceLiveSession, load_samples
from qfit.web.guard import Settings
from tests.sample_problems import PRICES, conflict_edges, franchise_problem

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples"
DOCKER = shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
PASSCODE = "correct horse battery staple"
SECRET = "ab" * 32
COST = 0.42
EXPECTED = {
    "downlink": ("Book Sentinel ground station passes", ["passes.csv"]),
    "franchises": ("Award exclusive franchise territories", ["candidate_towns.csv"]),
    "portfolio": ("Choose a diversified stock portfolio", ["daily_closes.csv"]),
    "solar": ("Fund consented solar farms", ["consented_solar_farms.csv"]),
}
TICKERS = ["AMD", "AVGO", "BAC", "COP", "CVX", "GS", "JNJ", "JPM", "KO", "MA", "MS", "MSFT", "NVDA", "PEP", "V", "XOM"]
COLUMNS = {
    "daily_closes.csv": ["date", *TICKERS],
    "candidate_towns.csv": ["town", "lat", "lon"],
    "consented_solar_farms.csv": ["repd_ref", "site", "developer", "capacity_mw", "lat", "lon"],
    "passes.csv": ["pass_id", "satellite", "station", "start_utc", "end_utc", "max_elevation_deg"],
}
SENTENCE = re.compile(r"[A-Z][^.?!]*(?:\.\d[^.?!]*)*[.?]")


def test_samples_are_well_formed():
    samples = load_samples(SAMPLES)
    expected = {k: v for k, v in EXPECTED.items() if k != "portfolio" or PRICES.exists()}  # fetched by a script
    assert {s["id"]: (s["title"], s["files"]) for s in samples} == expected
    for s in samples:
        assert SENTENCE.sub("", s["prompt"]).strip() == "", s["prompt"]
        assert "Pasqal's emulator" in s["prompt"], s["id"]  # every sample asks for the emulator run
        for path in (SAMPLES / s["id"]).iterdir():
            assert "\u2014" not in path.read_text(encoding="utf-8"), path
        for name in s["files"]:
            df = pd.read_csv(SAMPLES / s["id"] / name)
            assert list(df.columns) == COLUMNS[name] and len(df) and not df.isna().any().any(), name

    if PRICES.exists():
        closes = pd.read_csv(PRICES, parse_dates=["date"], index_col="date")
        assert len(closes) > 450 and closes.index.is_monotonic_increasing and (closes > 0).all().all()

    towns = pd.read_csv(SAMPLES / "franchises" / "candidate_towns.csv")
    assert len(towns) == 16 and towns.lat.between(51.9, 53.4).all() and towns.lon.between(-2.8, -0.2).all()

    farms = pd.read_csv(SAMPLES / "solar" / "consented_solar_farms.csv")
    assert len(farms) == 16 and farms.repd_ref.is_unique and (farms.capacity_mw >= 5).all()
    assert farms.lat.between(51.5, 52.1).all() and farms.lon.between(-1.2, -0.4).all()

    passes = pd.read_csv(SAMPLES / "downlink" / "passes.csv", parse_dates=["start_utc", "end_utc"])
    assert len(passes) == 15 and passes.satellite.nunique() == 4 and passes.station.nunique() == 3
    assert (passes.end_utc > passes.start_utc).all() and passes.start_utc.dt.date.nunique() == 1
    edges = conflict_edges(passes)
    assert 5 <= len(edges) <= 20
    problem = parse_problem({"name": "Downlink passes", "objective": "Most data",
                             "nodes": [{"id": p} for p in passes.pass_id], "conflict": {"kind": "edges", "edges": edges}})
    assert len(embed_problem(problem).qubit_ids) <= 16  # small enough for the exact emulator


# The end-to-end run below drives the real tool handlers in a real workspace container, with a scripted agent in
# place of the model, so it spends nothing.

CHART_SCRIPT = """\
import altair as alt
import pandas as pd
from workspace import show

towns = pd.read_csv("/workspace/inputs/candidate_towns.csv")
towns.to_csv("/workspace/outputs/towns_by_latitude.csv", index=False)
chart = alt.Chart(towns).mark_bar().encode(x=alt.X("lat:Q", title="Latitude", scale=alt.Scale(zero=False)),
                                           y=alt.Y("town:N", sort="-x", title=None))
show(chart, "Towns by latitude")
"""
CHART = "/workspace/outputs/towns-by-latitude.vl.json"
QUTIP_ATOMS = 12  # without the emulator venv, runs fall back to QuTiP, whose spacing floor rises past 12 atoms


TOOLS: dict = {}
CALLS: list[tuple[str, dict]] = []


class DepotAgent(StubClient):
    """Works the depot sample through the real tools, as the agent would, then ends the turn."""

    async def receive_response(self):
        yield INIT
        steps = [
            ("bash", {"command": f"python - <<'EOF'\n{CHART_SCRIPT}EOF", "description": "Chart the towns"}),
            ("publish", {"path": CHART, "type": "chart", "title": "Towns by latitude"}),
            ("write", {"file_path": "/workspace/work/problem.json", "content": json.dumps(franchise_problem(QUTIP_ATOMS))}),
            ("run_quantum", {"problem_path": "/workspace/work/problem.json"}),
            ("quantum_status", {"job_id": "q1", "wait_s": 90}),  # measured at 17 to 20 s
            ("read", {"file_path": "/workspace/quantum/q1.json"}),
            ("record_fit", {"verdict": "fits", "core": "choosing franchise towns",
                            "reasons": ["Each town is one atom and each pair closer than 40 km is a blockade."],
                            "sentence": "This problem fits a neutral-atom machine as it stands."}),
        ]
        for name, args in steps:
            CALLS.append((name, await TOOLS[name](args)))
        yield result(cost=COST)
        self.queries.append("done")


@pytest.fixture
def live_app(tmp_path, monkeypatch, fake_keys):
    if not DOCKER:
        pytest.skip("Docker is not available")
    container.ensure_image()
    clean_env(monkeypatch)
    monkeypatch.chdir(REPO)
    monkeypatch.setattr(routes, "memory_available", lambda: 8 * 1024**3)
    monkeypatch.setattr(routes, "MIN_FREE_DISK_BYTES", 0)  # /tmp may be a small tmpfs
    TOOLS.clear()
    CALLS.clear()
    build = orchestrator.build_server

    def capture(*a):
        TOOLS.update({t.name: t.handler for t in orchestrator.build_tools(*a)})
        return build(*a)

    monkeypatch.setattr(orchestrator, "build_server", capture)

    async def factory(**k):
        return await WorkspaceLiveSession.start(**k, client_factory=lambda options: DepotAgent(options, []))

    runs = tmp_path / "runs"
    app = create_app(Settings(PASSCODE, SECRET, max_jobs=0, runs=runs, dist=tmp_path / "nodist",
                              basemap=tmp_path / "tiles"), session_factory=factory)
    yield app, runs
    label = instance_label(runs)
    for name in containers(label):  # a failed assertion must not leave a container behind
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def containers(label: str) -> list[str]:
    out = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={container.LABEL}={label}"],
                         capture_output=True, text=True, check=True)
    return out.stdout.split()


@contextmanager
def client_for(app):
    with TestClient(app, base_url="https://testserver") as c:
        assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        yield c


def wait(cond, timeout):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.1)


def start(c, app, **body):
    wait(lambda: app.state.preparing and app.state.preparing[0].done(), 300)
    r = c.post("/api/sessions", json={"mode": "live", **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_franchise_sample_end_to_end(live_app):
    app, runs = live_app
    towns = (SAMPLES / "franchises" / "candidate_towns.csv").read_bytes()
    prompt = next(x["prompt"] for x in load_samples(SAMPLES) if x["id"] == "franchises")
    with client_for(app) as c:
        sid = start(c, app)
        s = app.state.registry.sessions[sid]
        r = c.post(f"/api/sessions/{sid}/messages", data={"text": prompt},
                   files=[("files", ("candidate_towns.csv", towns, "text/csv"))])
        assert r.status_code == 202, r.text
        wait(lambda: not s.busy, 300)

        assert [name for name, _ in CALLS] == ["bash", "publish", "write", "run_quantum", "quantum_status", "read",
                                               "record_fit"]
        assert all(not out.get("is_error") for _, out in CALLS), CALLS
        status = json.loads(CALLS[4][1]["content"][0]["text"])
        assert (status["state"], status["backend"], status["atoms"], status["weights_used"]) == ("done", "local",
                                                                                                  QUTIP_ATOMS, False)
        assert WEIGHTED_LOCAL not in CALLS[5][1]["content"][0]["text"]
        q1 = json.loads((runs / sid / "workspace" / "quantum" / "q1.json").read_text())
        assert WEIGHTED_LOCAL not in q1["facts"]["statements"] and q1["facts"]["mismatches"] == 0

        events = s.log.events
        assert {"output", "fit", "quantum.job"} <= {e["type"] for e in events}
        assert contract.check(events) == []
        output = next(e["data"] for e in events if e["type"] == "output")
        chart = (runs / sid / "workspace" / "outputs" / "towns-by-latitude.vl.json").read_bytes()
        r = c.get(output["url"])
        assert r.status_code == 200 and r.content == chart and json.loads(chart)["mark"]["type"] == "bar"

        listed = c.get(f"/api/sessions/{sid}/files").json()
        assert listed["inputs"] == [{"name": "candidate_towns.csv", "bytes": len(towns)}]
        assert [f["path"] for f in listed["outputs"]] == ["towns-by-latitude.vl.json", "towns_by_latitude.csv"]
        assert [f["path"] for f in listed["work"]] == ["problem.json"]
        assert sid in [h["id"] for h in c.get("/api/history").json()]

        label = instance_label(runs)
        assert containers(label)
        assert c.post(f"/api/sessions/{sid}/close").status_code == 204
        assert containers(label) == []
        assert c.post(f"/api/sessions/{sid}/messages", data={"text": "And one more."}).status_code == 410
        assert c.get(output["url"]).content == chart

        new = start(c, app, continue_from=sid)
        assert (runs / new / "workspace" / "outputs" / "towns-by-latitude.vl.json").read_bytes() == chart
        assert app.state.registry.sessions[new].log.events[0]["data"]["continued_from"] == sid
        assert c.post(f"/api/sessions/{new}/close").status_code == 204
        assert containers(label) == []

    booked = [json.loads(line) for line in (runs / "spend.jsonl").read_text().splitlines()]
    assert [(b["session"], b["usd"]) for b in booked] == [(sid, COST)]
