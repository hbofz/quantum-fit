import json
from pathlib import Path

import pytest

from qfit.web import contract

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "web" / "tests" / "fixtures"


def test_check_names_missing_key():
    fit = {"type": "fit", "at": 1.0, "agent": "orchestrator", "data": {"verdict": "fits", "core": "c", "reasons": []}}
    assert contract.check([fit]) == ["line 1 (fit): fit is missing sentence"]


def test_check_flags_home_path():
    home = str(Path.home())
    text = {"type": "agent.text", "at": 1.0, "agent": "orchestrator", "data": {"text": f"cannot read {home}/x.csv"}}
    assert len(contract.check([text])) == 1


def test_check_tolerates_small_at_jitter():
    def at(t):
        return {"type": "session.finished", "at": t, "agent": "orchestrator", "data": {}}

    assert contract.check([at(10.0), at(9.97)]) == []
    assert len(contract.check([at(10.0), at(9.8)])) == 1


def test_check_flags_unknown_type():
    assert len(contract.check([{"type": "agent.thinking", "at": 1.0, "agent": "orchestrator", "data": {}}])) == 1


@pytest.mark.parametrize("name", ["portfolio", "depots"])
def test_committed_fixtures_meet_contract(name):
    lines = [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text().splitlines()]
    assert lines[0]["type"] == "session.started"
    assert contract.check(lines) == []


def test_delta_contract():
    problems = contract.check([{"type": "agent.delta", "at": 1.0, "agent": "orchestrator", "data": {"text": "a"}}])
    assert "line 1 (agent.delta): agent.delta is missing index" in problems
    assert "line 1 (agent.delta): agent.delta is missing offset" in problems
