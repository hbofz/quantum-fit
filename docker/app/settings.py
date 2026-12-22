"""The site's settings file: save-key reads an Anthropic key from stdin and saves it, passcode prints the passcode."""
import os
import secrets
import sys
import tempfile
from pathlib import Path

from qfit.agent.config import read_env
from qfit.web.keycheck import KeyRefused, key_owner

ENV_FILE = Path("~/.config/qfit/env").expanduser()


def save(key: str) -> None:
    """Check the key and write it with the site's limits, keeping the passcode and secret already there. Raises
    KeyRefused, and leaves the file alone, when the key does not work."""
    key_owner(key)
    old = read_env(ENV_FILE, lambda name: name in ("QFIT_PASSCODE", "QFIT_SECRET"))
    settings = {"ANTHROPIC_API_KEY": key.strip(),
                "QFIT_PASSCODE": old.get("QFIT_PASSCODE") or secrets.token_hex(10),
                "QFIT_SECRET": old.get("QFIT_SECRET") or secrets.token_hex(32),
                "QFIT_USD": "20", "QFIT_MAX_JOBS": "0"}
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, new = tempfile.mkstemp(dir=ENV_FILE.parent)  # mode 600 from the start
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(f"{name}={value}\n" for name, value in settings.items())
        os.replace(new, ENV_FILE)
    except BaseException:
        os.unlink(new)  # it holds the key
        raise


def main(command: str) -> None:
    if command == "save-key":
        try:
            save(sys.stdin.read())
        except KeyRefused as e:
            sys.exit(str(e))
        print("Key saved.")
    elif command == "passcode":
        passcode = read_env(ENV_FILE, lambda name: name == "QFIT_PASSCODE").get("QFIT_PASSCODE")
        if not passcode:
            sys.exit("No key has been saved yet, so there is no passcode.")
        print(passcode)
    else:
        sys.exit("usage: settings.py save-key|passcode")


if __name__ == "__main__":
    main(sys.argv[1])
