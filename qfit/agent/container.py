"""A long-lived, network-less workspace container per session, with the session folder as /workspace."""
import hashlib
import json
import math
import os
import posixpath
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from qfit.agent.errors import ToolError

IMAGE = "qfit-workspace:1"
DOCKERFILE_DIR = Path(__file__).resolve().parents[2] / "docker" / "workspace"
LABEL = "qfit.workspace"  # its value is the instance label of the site that started the container
IDLE_S = 1200
READ_ONLY_AREAS = ("inputs", "reference", "quantum")
AREAS = ("inputs", "outputs", "work", "reference", "quantum", ".jobs", ".home", ".previews")
MAX_EXEC_BYTES = 1_000_000  # kept per stream; the rest is counted, not stored
MEMORY_MB = 4096  # per workspace container; the site is rarely busy, so two at once can still fit beside the rest

_build_lock = threading.Lock()
_systemd_cgroups: bool | None = None  # whether Docker puts containers at /sys/fs/cgroup/system.slice/docker-<id>.scope


def systemd_cgroups() -> bool:
    """Docker's systemd cgroup driver on cgroup v2, the usual Linux setup; anything else turns OOM detection off."""
    global _systemd_cgroups
    if _systemd_cgroups is None:
        try:
            info = subprocess.run(["docker", "info", "-f", "{{.CgroupDriver}} {{.CgroupVersion}}"],
                                  capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired:
            return False  # ask again next time
        _systemd_cgroups = info.stdout.strip() == "systemd 2"
    return _systemd_cgroups


def image_hash() -> str:
    digest = hashlib.sha256()
    for name in ("Dockerfile", "requirements.txt", "workspace.py"):
        digest.update((DOCKERFILE_DIR / name).read_bytes())
    return digest.hexdigest()[:12]


def instance_label(runs: Path) -> str:
    return hashlib.sha256(str(Path(runs).resolve()).encode()).hexdigest()[:12]


def image_ready() -> bool:
    """Whether the image exists and was built from the current files."""
    found = subprocess.run(["docker", "image", "inspect", "-f", "{{json .Config.Labels}}", IMAGE],
                           capture_output=True, text=True)
    return found.returncode == 0 and (json.loads(found.stdout) or {}).get("qfit.hash") == image_hash()


def ensure_image() -> None:
    with _build_lock:
        if not image_ready():
            subprocess.run(["docker", "build", "--label", f"qfit.hash={image_hash()}", "-t", IMAGE,
                            str(DOCKERFILE_DIR)], capture_output=True, check=True)


@dataclass
class ExecResult:
    stdout: bytes
    stderr: bytes
    exit_code: int
    timed_out: bool
    dropped: int  # bytes counted past MAX_EXEC_BYTES across both streams


def _read_head(pipe, head: list[bytes], total: list[int]) -> None:
    """Keep the first MAX_EXEC_BYTES of a pipe and count the rest without storing them."""
    while chunk := pipe.read(65536):
        if total[0] < MAX_EXEC_BYTES:
            head.append(chunk[:MAX_EXEC_BYTES - total[0]])
        total[0] += len(chunk)


def _feed(pipe, data: bytes | None) -> None:
    try:
        if data:
            pipe.write(data)
        pipe.close()
    except (BrokenPipeError, ValueError):  # the client exited before reading everything
        pass


def to_container(path: str) -> str:
    """The absolute /workspace path a tool argument names; relative paths start in /workspace/work."""
    full = posixpath.normpath(posixpath.join("/workspace/work", path))
    if full != "/workspace" and not full.startswith("/workspace/"):
        raise ToolError("Paths must be inside /workspace.")
    return full


def area_of(container_path: str) -> str:
    """The top folder under /workspace that a path is in, or "" for /workspace itself."""
    rest = posixpath.relpath(container_path, "/workspace")
    return "" if rest == "." else rest.split("/")[0]


def confined_open(root: Path, relative: str, max_bytes: int) -> bytes:
    """Read a regular file under root without following a final symlink, blocking on a FIFO, or leaving root."""
    if os.path.isabs(relative) or ".." in Path(relative).parts:
        raise ToolError("That path is not allowed.")
    missing = ToolError(f"No file at /workspace/{relative}.")
    try:
        fd = os.open(Path(root) / relative, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise missing from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not Path(os.path.realpath(f"/proc/self/fd/{fd}")).is_relative_to(
                Path(root).resolve()):
            raise missing
        too_big = ToolError(f"/workspace/{relative} is larger than {max_bytes // 1_048_576} MB.")
        if info.st_size > max_bytes:
            raise too_big
        with os.fdopen(os.dup(fd), "rb") as f:
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:  # it grew after the stat
            raise too_big
        return data
    finally:
        os.close(fd)


def remove_stale(label: str) -> int:
    """Remove every workspace container this site instance labelled, running or not, and say how many."""
    ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={LABEL}={label}"], capture_output=True,
                         text=True, check=True).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=60)
    return len(ids)


class Workspace:
    """One session's container. Every method blocks; async callers use asyncio.to_thread."""

    def __init__(self, root: Path, name: str, label: str, memory_mb: int = MEMORY_MB):
        self.root = Path(root).resolve()
        self.name = name
        self.label = label
        self.memory_mb = memory_mb
        self._cid: str | None = None  # full container id, for its cgroup's memory.events
        self._oom_seen: tuple[int, int] | None = None  # (oom, oom_kill) from memory.events at the last check
        self._oom_lock = threading.Lock()
        self.last_used = time.monotonic()
        self._start_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._jobs: list[str] = []  # background jobs started in the current container
        self._job_count = 0
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        for area in AREAS:
            (self.root / area).mkdir(exist_ok=True)

    def running(self) -> bool:
        found = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", self.name], capture_output=True,
                               text=True)
        return found.stdout.strip() == "true"

    def start(self) -> None:
        """Start the container unless it is running. Never builds the image."""
        with self._start_lock:
            if self.running():
                return
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=60)
            ws = str(self.root)
            cmd = ["docker", "run", "-d", "--init", "--name", self.name, "--label", f"{LABEL}={self.label}",
                   "--log-driver", "none", "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,size=256m",
                   "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                   "--user", f"{os.getuid()}:{os.getgid()}", "--pids-limit", "256", "--cpus", "2",
                   "--memory", f"{self.memory_mb}m", "--memory-swap", f"{self.memory_mb}m", "--oom-score-adj", "500",
                   "--ulimit", "fsize=536870912:536870912", "-v", f"{ws}:/workspace"]
            for area in READ_ONLY_AREAS:
                cmd += ["-v", f"{ws}/{area}:/workspace/{area}:ro"]
            cmd += ["-w", "/workspace/work", IMAGE, "sleep", "infinity"]
            started = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if started.returncode != 0:
                raise ToolError("The workspace computer could not start. Try again in a moment.")
            with self._oom_lock:
                self._cid, self._oom_seen = started.stdout.strip() or None, (0, 0)
            with self._jobs_lock:
                self._jobs.clear()  # background jobs of an earlier container died with it

    def exec(self, argv: list[str], stdin: bytes | None = None, timeout_s: float = 120,
             workdir: str = "/workspace/work") -> ExecResult:
        """Run argv in the container, killed after timeout_s seconds."""
        self.last_used = time.monotonic()
        if not self.running():
            self.start()
        cmd = ["docker", "exec", "-i", "-w", workdir, self.name, "timeout", "-k", "5",
               str(max(1, math.ceil(timeout_s))), *argv]
        started = time.monotonic()
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = ([], [0]), ([], [0])
        threads = [threading.Thread(target=_feed, args=(proc.stdin, stdin), daemon=True)] + [
            threading.Thread(target=_read_head, args=(pipe, *buf), daemon=True)
            for pipe, buf in ((proc.stdout, out), (proc.stderr, err))]
        for t in threads:
            t.start()
        try:
            proc.wait(timeout=timeout_s + 30)
            elapsed = time.monotonic() - started
            # Elapsed time decides, because an out-of-memory kill also exits 137.
            timed_out = proc.returncode == 124 or elapsed >= timeout_s
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            timed_out = True
        for t in threads:
            t.join()
        self.last_used = time.monotonic()
        dropped = max(out[1][0] - MAX_EXEC_BYTES, 0) + max(err[1][0] - MAX_EXEC_BYTES, 0)
        return ExecResult(b"".join(out[0]), b"".join(err[0]), proc.returncode, timed_out, dropped)

    def new_oom_kills(self) -> str | None:
        """Whether the kernel killed a process in this container (background jobs included) since the last call:
        "limit" when it went over the container's own memory limit, "machine" when the whole machine ran short,
        else None (also when it can't be read). The first call on a container already running only sets the baseline.
        A kill in a container that is then removed for idling is not seen; the job's .exit file still says 137."""
        with self._oom_lock:
            counts = self._oom_counts()
            if counts is None:
                return None
            seen = self._oom_seen
            if seen is None:
                self._oom_seen = counts
                return None
            if counts[1] <= seen[1]:
                return None  # "oom" can rise just before its kill lands; leave it for the read that sees the kill
            self._oom_seen = (max(seen[0], counts[0]), counts[1])
            # memory.events "oom" counts only this cgroup reaching its limit; "oom_kill" counts kills by any OOM killer
            return "limit" if counts[0] > seen[0] else "machine"

    def _oom_counts(self) -> tuple[int, int] | None:
        """(oom, oom_kill) for the running container. Caller holds _oom_lock."""
        if not systemd_cgroups():
            return None
        for _ in range(2):  # a second try after looking the id up again, in case the container was replaced
            if self._cid is None:
                try:
                    found = subprocess.run(["docker", "inspect", "--type", "container", "-f",
                                            "{{.State.Running}} {{.Id}}", self.name],
                                           capture_output=True, text=True, timeout=10)
                except subprocess.TimeoutExpired:
                    return None
                running, _, cid = found.stdout.strip().partition(" ")
                if running != "true" or not cid:
                    return None  # stopped, removed or still starting: nothing to read, and nothing to give up on
                self._cid, self._oom_seen = cid, None  # one we didn't start may have older kills: baseline only
            try:
                events = Path(f"/sys/fs/cgroup/system.slice/docker-{self._cid}.scope/memory.events").read_text()
                fields = dict(line.split() for line in events.splitlines())
                return int(fields["oom"]), int(fields["oom_kill"])
            except (OSError, KeyError, ValueError):
                self._cid = None  # stopped or replaced since: look it up again
        return None

    def background(self, command: str) -> str:
        """Start a shell command that outlives the call; its output goes to /workspace/.jobs/<id>.log."""
        self.last_used = time.monotonic()
        if not self.running():
            self.start()
        with self._jobs_lock:
            self._job_count += 1
            while (self.root / ".jobs" / f"j{self._job_count}.log").exists():  # left by an earlier server
                self._job_count += 1
            job = f"j{self._job_count}"
            self._jobs.append(job)
        script = f'bash -c "$1" > /workspace/.jobs/{job}.log 2>&1; echo $? > /workspace/.jobs/{job}.exit'
        subprocess.run(["docker", "exec", "-d", self.name, "bash", "-c", script, "_", command],
                       capture_output=True, check=True, timeout=60)
        return job

    def job_done(self, job_id: str) -> int | None:
        """The job's exit code once it has finished, else None."""
        try:
            return int(confined_open(self.root, f".jobs/{job_id}.exit", 100))
        except (ToolError, ValueError):  # not written yet, or caught half written
            return None

    def busy(self) -> bool:
        with self._jobs_lock:
            jobs = list(self._jobs)
        return any(self.job_done(job) is None for job in jobs)

    def stop_if_idle(self, now: float, idle_s: float = IDLE_S) -> bool:
        """Remove the container after idle_s seconds without use and no running job. The files stay."""
        if now - self.last_used < idle_s or self.busy():
            return False
        self.remove()
        return True

    def remove(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=60)
