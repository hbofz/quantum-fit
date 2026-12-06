"""API keys and the model profile a session runs with."""
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

KEY_NAMES = ("ANTHROPIC_API_KEY",)


def read_env(path: Path, keep: Callable[[str], bool]) -> dict[str, str]:
    """The KEY=value lines in path whose name passes keep, with quotes around each value removed; a later line wins."""
    env = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and keep(name.strip()):
                env[name.strip()] = value.strip().strip("'\"")
    return env


def load_keys(path: Path = Path("~/.config/qfit/env").expanduser()) -> dict[str, str]:
    """The API keys from KEY=value lines in path, overridden by the process environment."""
    keys = read_env(path, lambda name: name in KEY_NAMES)
    keys.update({k: os.environ[k] for k in KEY_NAMES if os.environ.get(k)})
    if not keys.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(f"ANTHROPIC_API_KEY is not set; add it to {path} or the environment.")
    return keys


@dataclass(frozen=True)
class Profile:
    name: str
    orchestrator_model: str
    effort: str
    max_budget_usd: float


PROFILE = Profile("default", "claude-opus-5-5", "high", 6.00)

# List prices in dollars per million tokens, used to bound what a turn spent when no cost report arrives. Cache writes
# are at the one-hour rate and cache reads at the higher of the two published figures, so an estimate errs high.
# One model's rates; update this table when the model changes, and add a row for each model a session uses.
PRICES_PER_MTOK = {"claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 8.00, "cache_read": 0.40}}
MAX_OUTPUT_TOKENS = 128_000  # Opus 5.5's largest output per call
