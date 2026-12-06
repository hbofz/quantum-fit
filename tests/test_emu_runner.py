import json
import subprocess
import sys
from pathlib import Path

import pytest

from qfit.quantum.emu_runner import run, settings_for

RUNNER = Path(__file__).resolve().parents[1] / "qfit" / "quantum" / "emu_runner.py"


def fake_simulate(calls):
    def simulate(sequence, emulator, shots, settings):
        calls.append((sequence, emulator, shots, settings))
        return {"010": 7, "101": 3}, "emu-sv 9.9.9"

    return simulate


def test_settings_for_each_emulator():
    assert settings_for({"emulator": "sv", "shots": 10}) == {"dt": 10}
    assert settings_for({"emulator": "sv", "shots": 10, "dt": 5}) == {"dt": 5}
    assert settings_for({"emulator": "mps", "shots": 10}) == {"max_bond_dim": 32, "precision": 1e-4, "dt": 20}
    explicit = {"emulator": "mps", "shots": 10, "max_bond_dim": 64, "precision": 1e-5, "dt": 5}
    assert settings_for(explicit) == {"max_bond_dim": 64, "precision": 1e-5, "dt": 5}
    bad = [
        ({"emulator": "gpu", "shots": 10}, "emulator"),
        ({"emulator": "sv", "shots": 0}, "shots"),
        ({"emulator": "sv", "shots": 2.5}, "shots"),
        ({"emulator": "sv", "shots": True}, "shots"),
        ({"emulator": "mps", "shots": 10, "max_bond_dim": 0}, "max_bond_dim"),
        ({"emulator": "sv", "shots": 10, "dt": 0}, "dt"),
        ({"emulator": "sv", "shots": 10, "dt": "10"}, "dt"),
    ]
    for request, field in bad:
        with pytest.raises(ValueError) as caught:
            settings_for(request)
        assert str(caught.value).startswith(field)


def test_run_contract():
    calls = []
    request = {"sequence": '{"version": "1"}', "emulator": "sv", "shots": 10, "dt": 7}
    out = run(request, fake_simulate(calls))
    assert set(out) == {"counts", "emulator", "settings", "seconds", "nice"}
    assert out["counts"] == {"010": 7, "101": 3}
    assert out["emulator"] == "emu-sv 9.9.9"
    assert calls == [('{"version": "1"}', "sv", 10, {"dt": 7})]


def test_runner_imports_no_qfit_and_no_torch():
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('emu_runner', {str(RUNNER)!r})\n"
        "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
        "print(sorted(n for n in sys.modules if n.startswith(('qfit', 'torch'))))\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_main_bad_request_exits_1():
    out = subprocess.run(
        [sys.executable, "-I", str(RUNNER)], input=json.dumps({"emulator": "gpu"}), capture_output=True, text=True
    )
    assert out.returncode == 1
    assert "emulator" in out.stderr
    assert out.stdout == ""
