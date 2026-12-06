"""The event shapes the web view relies on, and a check that a stream of wire events meets them.

A wire event is {"type", "at", "agent", "data"}. REQUIRED maps each type to the keys its data must have.
"""
from collections.abc import Iterable
from pathlib import Path

from qfit.agent.events import TYPES

WEB_TYPES = ("session.started", "user.message", "session.closed")
AT_SLACK_S = 0.05  # events from the quantum thread can land a few milliseconds out of order

REQUIRED: dict[str, set[str]] = {
    "session.started": {"mode", "profile", "budget_usd"},
    "user.message": {"text", "files"},
    "session.closed": {"reason"},
    "agent.delta": {"text", "index", "offset"},
    "output": {"id", "title", "type", "format", "caption", "version", "url", "download_url", "source", "bytes",
               "previews"},
    "fit": {"verdict", "core", "reasons", "sentence"},
    "quantum.job": {"job_id", "state", "backend", "emulator", "atoms", "shots", "weights_used", "elapsed_s",
                    "expected_s", "replayed"},
}


def _strings(value) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def check(lines: Iterable[dict], home: str = str(Path.home())) -> list[str]:
    """One plain message per problem found; an empty list means the stream meets the contract."""
    problems, latest = [], None
    for i, line in enumerate(lines):
        where = f"line {i + 1} ({line.get('type')})"
        for k in ("type", "at", "agent", "data"):
            if k not in line:
                problems.append(f"{where}: missing {k}")
        type = line.get("type")
        if type not in TYPES + WEB_TYPES:
            problems.append(f"{where}: unknown type")
            continue
        at = line.get("at")
        if isinstance(at, (int, float)):
            if latest is not None and at < latest - AT_SLACK_S:
                problems.append(f"{where}: at {at} is {latest - at:.3f} s before an earlier event")
            latest = at if latest is None else max(latest, at)
        data = line.get("data")
        if not isinstance(data, dict):
            problems.append(f"{where}: data is not an object")
            continue
        problems += [f"{where}: {type} is missing {p}" for p in sorted(REQUIRED.get(type, ())) if p not in data]
        if home and any(home in s for s in _strings(line)):
            problems.append(f"{where}: {type} contains the home directory path")
    return problems
