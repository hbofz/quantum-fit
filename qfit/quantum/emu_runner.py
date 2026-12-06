"""Run one Pulser sequence on Pasqal's emu-sv or emu-mps and print the counts.

Reads a JSON request on stdin and prints the JSON result as the last stdout line:

    {"sequence": <Sequence.to_abstract_repr()>, "emulator": "sv" | "mps", "shots": int,
     "max_bond_dim": 32, "precision": 1e-4, "dt": 20}

dt applies to both; max_bond_dim and precision only to mps. The script runs under the
emulators' own environment (deploy/make-emu-venv.sh), so it imports nothing from this package,
and torch, pulser and the emulators only when it simulates.
"""

import json
import os
import sys
import time

MAX_SHOTS = 100_000
DEFAULTS = {"sv": {"dt": 10}, "mps": {"max_bond_dim": 32, "precision": 1e-4, "dt": 20}}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def settings_for(request: dict) -> dict:
    emulator = request.get("emulator")
    if emulator not in ("sv", "mps"):
        raise ValueError(f"emulator must be sv or mps, not {emulator!r}")
    shots = request.get("shots")
    if not isinstance(shots, int) or isinstance(shots, bool) or not 1 <= shots <= MAX_SHOTS:
        raise ValueError(f"shots must be a whole number from 1 to {MAX_SHOTS}, not {shots!r}")
    settings = {}
    for field, default in DEFAULTS[emulator].items():
        value = request.get(field, default)
        if not _is_number(value) or value <= 0 or (field == "max_bond_dim" and not isinstance(value, int)):
            kind = "a positive whole number" if field == "max_bond_dim" else "a positive number"
            raise ValueError(f"{field} must be {kind}, not {value!r}")
        settings[field] = value
    return settings


def _simulate(sequence: str, emulator: str, shots: int, settings: dict) -> tuple[dict[str, int], str]:
    import importlib.metadata

    import torch
    from pulser import Sequence
    from pulser.backend import BitStrings

    torch.set_num_threads(int(os.environ.get("OMP_NUM_THREADS", "3")))
    seq = Sequence.from_abstract_repr(sequence)
    obs = [BitStrings(evaluation_times=[1.0], num_shots=shots)]
    if emulator == "sv":
        import emu_sv

        backend = emu_sv.SVBackend(seq, config=emu_sv.SVConfig(observables=obs, dt=settings["dt"], log_level=30))
    else:
        import emu_mps

        config = emu_mps.MPSConfig(observables=obs, log_level=30, **settings)
        backend = emu_mps.MPSBackend(seq, config=config)
    results = backend.run()
    counts = {k: int(v) for k, v in results.final_bitstrings.items()}
    package = f"emu-{emulator}"
    return counts, f"{package} {importlib.metadata.version(package)}"


def run(request: dict, simulate=_simulate) -> dict:
    settings = settings_for(request)
    sequence = request.get("sequence")
    if not isinstance(sequence, str):
        raise ValueError("sequence must be a string from Sequence.to_abstract_repr()")
    start = time.monotonic()
    counts, version = simulate(sequence, request["emulator"], request["shots"], settings)
    return {
        "counts": counts,
        "emulator": version,
        "settings": settings,
        "seconds": round(time.monotonic() - start, 3),
        "nice": os.nice(0),
    }


if __name__ == "__main__":
    # Under memory pressure the kernel should stop the emulator before the web server.
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    try:
        print(json.dumps(run(json.loads(sys.stdin.read()))), flush=True)
    except Exception as exc:
        print(str(exc) or type(exc).__name__, file=sys.stderr)
        sys.exit(1)
