"""Who may use the web app and how much it may spend: settings, the signed login cookie and the spend ledger."""
import hashlib
import hmac
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request

from qfit.agent.config import read_env
from qfit.quantum import placement

ENV_FILE = Path("~/.config/qfit/env").expanduser()
COOKIE = "qfit_auth"
COOKIE_S = 43200
OWN_KEY_COOKIE_S = 30 * 86400
DEMO = "demo"  # the owner of everything the passcode opens
RENDER = "*"  # the screenshot renderer's owner, which passes every owner check
RUNS = Path("runs")
CAP_USD = 150.0
MAX_JOBS = 50


@dataclass(frozen=True)
class Settings:
    passcode: str
    secret: str
    cap_usd: float = CAP_USD  # what the site's own key may spend in all, across every session
    live: bool = True
    runs: Path = RUNS
    basemap: Path = Path("data/basemap")
    dist: Path = Path("web/dist")
    max_jobs: int = MAX_JOBS
    self_url: str = ""
    emu_python: str = ""  # the Python of Pasqal's emulator environment; empty runs QuTiP locally instead
    key_code: str = ""  # the access code for signing in with your own Anthropic key; empty turns that door off


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """QFIT_* from KEY=value lines in env_file, overridden by the process environment. Error messages name the
    variable and the file, never a value."""
    if env_file.is_file() and env_file.stat().st_mode & 0o077:
        print(f"warning: {env_file} can be read by other users; chmod 600 it.", file=sys.stderr)
    env = read_env(env_file, lambda name: name.startswith("QFIT_"))
    env.update({k: v for k, v in os.environ.items() if k.startswith("QFIT_")})

    def bad(name: str, rule: str) -> RuntimeError:
        return RuntimeError(f"{name} {rule}; set it in {env_file} or the environment.")

    passcode, secret = env.get("QFIT_PASSCODE", ""), env.get("QFIT_SECRET", "")
    if len(passcode) < 16:
        raise bad("QFIT_PASSCODE", "must be at least 16 characters")
    try:
        secret_ok = len(bytes.fromhex(secret)) >= 32
    except ValueError:
        secret_ok = False
    if not secret_ok:
        raise bad("QFIT_SECRET", "must be at least 32 bytes of hex (openssl rand -hex 32)")
    try:
        total = float(env.get("QFIT_USD", CAP_USD))
    except ValueError:
        raise bad("QFIT_USD", "must be a number of US dollars") from None
    if not math.isfinite(total) or total <= 0:
        raise bad("QFIT_USD", "must be a positive number of US dollars")
    jobs = env.get("QFIT_MAX_JOBS", str(MAX_JOBS)).strip()
    if not (jobs.isascii() and jobs.isdigit()):
        raise bad("QFIT_MAX_JOBS", "must be a whole number of at least 0")
    key_code = env.get("QFIT_KEY_CODE", "")
    if key_code and len(key_code) < 8:
        raise bad("QFIT_KEY_CODE", "must be at least 8 characters when set")
    return Settings(passcode=passcode, secret=secret, cap_usd=total,
                    live=env.get("QFIT_LIVE", "on").strip().lower() not in ("off", "0", "false", "no"),
                    runs=Path(env.get("QFIT_RUNS") or RUNS), max_jobs=int(jobs),
                    emu_python=placement.emu_python() or "", key_code=key_code)


def encoded(text: str) -> bytes:
    """UTF-8 that never raises, so a lone surrogate from JSON compares as a wrong passcode."""
    return text.encode("utf-8", "surrogatepass")


def _sign(secret: str, expiry: str, owner: str, passcode: str, key_code: str) -> str:
    # the hash of the passcode, or of the access code for an own-key owner, is signed too, so changing it signs out
    # everyone who came in with it; a demo cookie signs what it always has, so the ones already out keep working
    code = hashlib.sha256(encoded(passcode if owner in (DEMO, RENDER) else key_code)).hexdigest()
    message = f"{expiry}.{code}" if owner == DEMO else f"{expiry}.{owner}.{code}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def make_cookie(secret: str, now: float, passcode: str, owner: str = DEMO, key_code: str = "") -> str:
    """expiry.mac for the demo, expiry.owner.mac for anyone else."""
    expiry = str(int(now + (COOKIE_S if owner in (DEMO, RENDER) else OWN_KEY_COOKIE_S)))
    middle = "" if owner == DEMO else f"{owner}."
    return f"{expiry}.{middle}{_sign(secret, expiry, owner, passcode, key_code)}"


def cookie_owner(secret: str, value: str | None, now: float, passcode: str, key_code: str = "") -> str | None:
    """The owner a cookie carries, or None when it is missing, malformed, expired or forged. Own-key cookies stop
    working when the door is turned off."""
    parts = (value or "").split(".")
    if len(parts) == 2:
        (expiry, mac), owner = parts, DEMO
    elif len(parts) == 3 and parts[1] not in ("", DEMO) and (parts[1] == RENDER or key_code):
        expiry, owner, mac = parts
    else:
        return None
    if not expiry.isascii() or not expiry.isdigit():
        return None
    good = hmac.compare_digest(mac.encode(), _sign(secret, expiry, owner, passcode, key_code).encode())
    return owner if good and int(expiry) > now else None


def request_owner(request: Request) -> str:
    """A route's dependency for the owner of the request's login cookie."""
    s: Settings = request.app.state.settings
    owner = cookie_owner(s.secret, request.cookies.get(COOKIE), time.time(), s.passcode, s.key_code)
    if owner is None:
        raise HTTPException(401, "Enter the passcode to continue.")
    return owner


class SpendLedger:
    """Live spend, one JSON line per booking, against a cap for all time."""

    def __init__(self, path: Path, cap_usd: float = CAP_USD):
        self.path, self.cap_usd = Path(path), cap_usd

    def add(self, session_id: str, usd: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(json.dumps({"at": time.time(), "session": session_id, "usd": usd}) + "\n")

    def _rows(self) -> list[tuple[str, float]]:
        rows = []
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                try:
                    row = json.loads(line)
                    rows.append((row["session"], float(row["usd"])))
                except (ValueError, KeyError, TypeError):  # a line cut short when the server stopped mid-write
                    continue
        return rows

    def spent(self) -> float:
        """Everything booked so far."""
        return sum((usd for _, usd in self._rows()), 0.0)

    def booked(self, session_id: str) -> float:
        """Everything booked for one session."""
        return sum((usd for session, usd in self._rows() if session == session_id), 0.0)

    def can_start(self, cap: float, reserved: float) -> bool:
        """reserved is what open live sessions may still spend; a new session reserves its whole cap."""
        return self.spent() + reserved + cap <= self.cap_usd
