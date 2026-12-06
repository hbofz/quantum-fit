"""Run sequences on Pasqal's cloud emulators, caching every answer by content so runs replay offline.

Every real submission is appended to a jobs log at submit time, so a crash while polling still leaves a record.
"""
import hashlib
import json
import os
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests.adapters
from pasqal_cloud.device.device_types import DeviceTypeName
from pasqal_cloud.utils.polling import NON_TERMINAL_STATUSES
from pulser import Sequence

HTTP_TIMEOUT_S = 120
_JOBS_LOG_LOCK = threading.Lock()  # sections run on concurrent threads


def bound_http_calls(timeout: float = HTTP_TIMEOUT_S) -> None:
    """Give every HTTP call that sets no timeout one (pasqal_cloud sets none on some calls). Idempotent."""
    send = requests.adapters.HTTPAdapter.send
    if getattr(send, "_bounded", False):
        return

    def bounded(self, request, *a, **kw):
        if kw.get("timeout") is None and len(a) < 2:  # send(request, stream, timeout, ...): a positional timeout stays
            kw["timeout"] = timeout
        return send(self, request, *a, **kw)

    bounded._bounded, bounded.__wrapped__ = True, send
    requests.adapters.HTTPAdapter.send = bounded


def load_login(path: Path | None = None) -> tuple[str, str]:
    """(username, password) from a private two-line file. Errors name the path, never the contents."""
    path = Path(path or os.environ.get("PASQAL_LOGIN_FILE") or Path.home() / ".config" / "pasqal" / "login")
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise RuntimeError(f"{path}: mode {mode:03o} lets group or others in, chmod 600 it")
        lines = [line.removesuffix("\r") for line in path.read_text().removesuffix("\n").split("\n")]
    except OSError as e:
        raise RuntimeError(f"{path}: cannot read the login file ({type(e).__name__})") from None
    except UnicodeDecodeError:
        raise RuntimeError(f"{path}: the login file is not text") from None
    if len(lines) != 2 or not all(lines):
        raise RuntimeError(f"{path}: the login file needs exactly two non-empty lines, username then password")
    return lines[0], lines[1]


def make_client():
    from pasqal_cloud.pasqal_cloud_client import PasqalCloudClient

    bound_http_calls()
    project_id = os.environ.get("PASQAL_PROJECT_ID")
    if not project_id:
        raise RuntimeError("PASQAL_PROJECT_ID is not set")
    username, password = load_login()
    return PasqalCloudClient(username=username, password=password, project_id=project_id)


class CountsCache:
    """Append-only JSONL of rows by content key; a torn last line is skipped and the next write starts on its own line."""

    def __init__(self, path: Path):
        self.path, self.rows, self._nl = Path(path), {}, False
        self._lock = threading.Lock()
        if self.path.exists():
            text = self.path.read_text()
            self._nl = bool(text) and not text.endswith("\n")
            for line in filter(str.strip, text.splitlines()):
                try:
                    row = json.loads(line)
                    self.rows[row.pop("key")] = row
                except (ValueError, KeyError, AttributeError):
                    print(f"{self.path}: skipping torn line {line[:60]!r}", file=sys.stderr)

    def get(self, key: str) -> dict | None:
        return self.rows.get(key)

    def put(self, key: str, row: dict) -> None:
        row = json.loads(json.dumps(row, default=str))  # what a reload would give back
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.path.open("a") as f:
            f.write(("\n" if self._nl else "") + json.dumps({"key": key, **row}) + "\n")
            self._nl, self.rows[key] = False, row


@dataclass
class JobResult:
    counts: dict[str, int]
    batch_id: str
    key: str
    replayed: bool
    queued_s: float | None
    ran_s: float | None


def _seconds(start: str | None, end: str | None) -> float | None:
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except (TypeError, ValueError):
        return None


class Emulator:
    """With a cache every answer is saved by content key; client=None then replays and a miss raises KeyError."""

    def __init__(self, client, emulator: str = "EMU_MPS", runs: int = 500, cache: CountsCache | None = None,
                 jobs_log: Path = Path("runs/emulator_jobs.jsonl"), poll_s: float = 10.0, deadline_s: float = 1800.0):
        self.client, self.emulator, self.runs, self.cache = client, emulator, runs, cache
        self.jobs_log, self.poll_s, self.deadline_s = Path(jobs_log), poll_s, deadline_s

    def key(self, seq: Sequence) -> str:
        return hashlib.sha256(f"{self.emulator}|{self.runs}|{seq.to_abstract_repr()}".encode()).hexdigest()

    def _create(self, seq: Sequence):
        batch = self.client.create_batch(seq.to_abstract_repr(), jobs=[{"runs": self.runs}],
                                         device_type=DeviceTypeName(self.emulator), wait=False, tags=["qfit"])
        self.jobs_log.parent.mkdir(parents=True, exist_ok=True)
        with _JOBS_LOG_LOCK, self.jobs_log.open("a") as f:
            f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "batch_id": batch.id, "key": self.key(seq),
                                "atoms": len(seq.register.qubit_ids), "emulator": self.emulator, "runs": self.runs}) + "\n")
        return batch

    def submit(self, seq: Sequence) -> str:
        return self._create(seq).id

    def status(self, batch_id: str) -> str:
        return self.client.get_batch(batch_id).status

    def _counts(self, batch) -> dict[str, int]:
        if batch.status != "DONE":
            raise RuntimeError(f"batch {batch.id} is {batch.status}, not DONE")
        job = batch.ordered_jobs[0]
        if job.status != "DONE":  # a batch can finish while its job failed
            raise RuntimeError(f"batch {batch.id} job is {job.status}: {'; '.join(job.errors or []) or 'no details'}")
        counts = job.result
        shots = sum(counts.values()) if counts else 0
        if shots != self.runs:
            raise RuntimeError(f"batch {batch.id} has {shots} shots, wanted {self.runs}")
        return dict(counts)

    def result(self, batch_id: str) -> dict[str, int]:
        return self._counts(self.client.get_batch(batch_id))

    def run(self, seq: Sequence, on_status: Callable[[str, float], None] | None = None,
            stop: threading.Event | None = None) -> JobResult:
        """Setting stop cancels the batch within one poll interval, or submits nothing if it is set first."""
        stop = stop or threading.Event()
        key = self.key(seq)
        row = self.cache.get(key) if self.cache is not None else None
        if row is not None:
            return JobResult(row["counts"], row["batch_id"], key, True, row.get("queued_s"), row.get("ran_s"))
        if self.client is None:
            raise KeyError("no cached result for this sequence; run with a client first")
        if stop.is_set():
            raise RuntimeError("stopped before submitting")

        batch = self._create(seq)
        t0 = time.monotonic()
        while True:
            elapsed = time.monotonic() - t0
            if on_status:
                try:
                    on_status(batch.status, elapsed)
                except Exception as e:  # a broken listener must not orphan a running batch
                    print(f"status callback for batch {batch.id} failed: {type(e).__name__}: {e}", file=sys.stderr)
            if batch.status not in NON_TERMINAL_STATUSES:
                break
            if elapsed >= self.deadline_s or stop.is_set():
                try:
                    self.client.cancel_batch(batch.id)
                except Exception as e:
                    print(f"cancelling batch {batch.id} failed: {type(e).__name__}: {e}", file=sys.stderr)
                if stop.is_set():
                    raise RuntimeError(f"batch {batch.id} cancelled because the run was stopped")
                raise TimeoutError(f"batch {batch.id} still {batch.status} after {self.deadline_s:g} s")
            stop.wait(self.poll_s)
            try:
                batch.refresh()
            except Exception as e:  # a transient fetch error must not abandon a running batch; the deadline bounds it
                print(f"refreshing batch {batch.id} failed: {type(e).__name__}: {e}", file=sys.stderr)

        res = JobResult(self._counts(batch), batch.id, key, False,
                        _seconds(batch.created_at, batch.start_datetime), _seconds(batch.start_datetime, batch.end_datetime))
        if self.cache is not None:
            self.cache.put(key, {"counts": res.counts, "batch_id": res.batch_id, "atoms": len(seq.register.qubit_ids),
                                 "emulator": self.emulator, "runs": self.runs, "queued_s": res.queued_s, "ran_s": res.ran_s})
        return res
