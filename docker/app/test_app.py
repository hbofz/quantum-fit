"""Tests against the built image, run from the host: uv run pytest docker/app/test_app.py

They use port 8490 and a container and volume called qfit-test, and remove both afterwards."""
import http.client
import json
import secrets
import socket
import subprocess
import time

import pytest

IMAGE = "ghcr.io/hbofz/quantum-fit-app:1"
NAME = VOLUME = "qfit-test"
PORT = 8490
DATA = f"/var/lib/docker/volumes/{VOLUME}/_data"
ENV_FILE = f"{DATA}/home/.config/qfit/env"
MOUNT = ["-v", f"{VOLUME}:{DATA}", "-e", f"QFIT_DATA={DATA}"]
KEY = f"sk-ant-made-up-{secrets.token_hex(8)}"
PASSCODE = secrets.token_hex(10)
SETTINGS = f"""ANTHROPIC_API_KEY={KEY}
QFIT_PASSCODE={PASSCODE}
QFIT_SECRET={secrets.token_hex(32)}
QFIT_USD=20
QFIT_MAX_JOBS=0
"""


def docker(*args, stdin=None, check=True, timeout=300):
    done = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    if check:
        assert done.returncode == 0, done.stderr
    return done


def inside(script, *command, check=True):
    """Run a Python script in the site's container as the site's user, with the variables the entrypoint sets."""
    return docker("exec", "-i", "-u", "qfit", "-e", f"HOME={DATA}/home", "-e", f"QFIT_RUNS={DATA}/runs",
                  "-e", "QFIT_EMU_PYTHON=/opt/emu-venv/bin/python", NAME, *(command or ("python", "-")),
                  stdin=script, check=check).stdout


def request(method, path, body=None):
    connection = http.client.HTTPConnection("localhost", PORT, timeout=10)
    try:
        headers = {"Origin": f"http://localhost:{PORT}", "Content-Type": "application/json"}
        connection.request(method, path, json.dumps(body) if body else None, headers)
        return connection.getresponse().status
    finally:
        connection.close()


def wait_for_site():
    for _ in range(120):
        try:
            if request("GET", "/") == 200:
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.5)
    logs = docker("logs", NAME)
    pytest.fail(f"the site did not start:\n{logs.stdout}{logs.stderr}")


def run_site():
    docker("run", "-d", "--init", "--name", NAME, "--security-opt", "seccomp=unconfined",
           "-p", f"127.0.0.1:{PORT}:8480", "-v", "/var/run/docker.sock:/var/run/docker.sock", *MOUNT, IMAGE)
    wait_for_site()


@pytest.fixture(scope="module", autouse=True)
def site():
    docker("image", "inspect", IMAGE)  # so a missing image fails here instead of being looked for online
    docker("volume", "create", VOLUME)
    try:
        docker("run", "--rm", "-i", *MOUNT, "--entrypoint", "sh", IMAGE, "-c",
               f"cd {DATA} && install -d -o qfit home home/.config home/.config/qfit && umask 077 && "
               f"cat > {ENV_FILE} && chown qfit {ENV_FILE}", stdin=SETTINGS)
        run_site()
        yield
    finally:
        docker("rm", "-f", NAME, check=False)
        docker("volume", "rm", VOLUME, check=False)


def test_wrong_key_is_refused():
    done = docker("run", "-i", "--rm", *MOUNT, IMAGE, "save-key", stdin="sk-ant-wrong", check=False)
    output = done.stdout + done.stderr
    assert done.returncode == 1
    assert len(output.strip().splitlines()) == 1 and "Traceback" not in output
    assert "sk-ant-wrong" not in output
    assert inside(None, "cat", ENV_FILE) == SETTINGS


def test_saving_keeps_the_passcode():
    script = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, "/app/docker/app")
import settings
from qfit.web.guard import load_settings
settings.key_owner = lambda key: "someone"
path, seen = Path.home() / ".config/qfit/env", []
for key in ("sk-ant-first", "sk-ant-second\\n"):
    settings.save(key)
    s = load_settings(path)
    seen.append([s.passcode, s.secret, s.cap_usd, s.max_jobs, oct(path.stat().st_mode & 0o777)])
print(json.dumps([seen, settings.read_env(path, lambda name: name == "ANTHROPIC_API_KEY")]))
"""
    done = docker("run", "--rm", "-i", "-u", "qfit", "-e", "HOME=/tmp/home", "--entrypoint", "python", IMAGE, "-",
                  stdin=script)
    (first, second), key = json.loads(done.stdout)
    assert first == second
    passcode, secret, usd, jobs, mode = first
    assert len(passcode) == 20 and len(bytes.fromhex(secret)) == 32
    assert (usd, jobs, mode) == (20, 0, "0o600")
    assert key == {"ANTHROPIC_API_KEY": "sk-ant-second"}


def test_site_answers_on_this_computer_only():
    assert request("GET", "/") == 200
    assert docker("port", NAME).stdout.split() == ["8480/tcp", "->", f"127.0.0.1:{PORT}"]


def test_sign_in():
    printed = docker("run", "--rm", *MOUNT, IMAGE, "passcode").stdout
    assert printed == PASSCODE + "\n"
    assert request("POST", "/api/login", {"passcode": printed.strip()}) == 204
    assert request("POST", "/api/login", {"passcode": "not the passcode"}) == 401


def test_server_is_not_root():
    rows = [row.split(maxsplit=2) for row in docker("top", NAME, "-eo", "pid,uid,args").stdout.splitlines()]
    assert [uid for _, uid, args in rows if "qfit web serve" in args] == ["1000"]


def test_sandbox_shares_files():
    out = inside("""
import os
from pathlib import Path
from qfit.agent.container import Workspace, instance_label
runs = Path(os.environ["QFIT_RUNS"])
ws = Workspace(runs / "shared" / "workspace", "qfit-test-ws", instance_label(runs))
try:
    ws.start()
    print(ws.exec(["sh", "-c", "echo hi > /workspace/work/a"]).exit_code)
    print((ws.root / "work" / "a").read_text().strip())
    print(ws.exec(["touch", "/workspace/quantum/a"]).exit_code != 0)
finally:
    ws.remove()
""")
    assert out.split() == ["0", "hi", "True"]


def test_chromium_starts_with_its_sandbox():
    out = inside("""
from qfit.cli import restrict_environment
restrict_environment()
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(chromium_sandbox=True)
    page = browser.new_page()
    print(page.goto("http://127.0.0.1:8470/").status)
    page.wait_for_selector("input[type=password]")  # the sign-in form, so the page's scripts ran too
    browser.close()
""")
    assert out.strip() == "200"


def test_emulator_runs():
    # the three atoms and one pulse that deploy/make-emu-venv.sh checks a new environment with
    job = inside("""
import json
from pulser import Pulse, Register, Sequence
from pulser.devices import AnalogDevice
seq = Sequence(Register.from_coordinates([(0, 0), (6, 0), (12, 0)], prefix="q"), AnalogDevice)
seq.declare_channel("ryd", "rydberg_global")
seq.add(Pulse.ConstantPulse(1000, 3.0, 0.0, 0.0), "ryd")
print(json.dumps({"sequence": seq.to_abstract_repr(), "emulator": "sv", "shots": 200}))
""")
    out = inside(job, "/opt/emu-venv/bin/python", "-I", "/app/qfit/quantum/emu_runner.py")
    assert sum(json.loads(out.splitlines()[-1])["counts"].values()) == 200


def test_restart_keeps_everything():
    inside(None, "sh", "-c", 'echo kept > "$QFIT_RUNS/note"')
    docker("rm", "-f", NAME)
    run_site()
    assert docker("run", "--rm", *MOUNT, IMAGE, "passcode").stdout.strip() == PASSCODE
    assert inside(None, "sh", "-c", 'cat "$QFIT_RUNS/note"') == "kept\n"


def test_stop_cleans_up_with_a_page_open():
    inside("""
import os
from pathlib import Path
from qfit.agent.container import Workspace, instance_label
runs = Path(os.environ["QFIT_RUNS"])
Workspace(runs / "left" / "workspace", "qfit-test-ws", instance_label(runs)).start()
""")
    try:
        with socket.create_connection(("127.0.0.1", PORT)) as page:
            # a request the server is still busy with, as it is with the event stream of an open page
            page.sendall(b"POST /api/login HTTP/1.1\r\nHost: localhost\r\nContent-Length: 50\r\n\r\n{")
            time.sleep(1)
            started = time.monotonic()
            docker("stop", "-t", "60", NAME)
            assert time.monotonic() - started < 30
        assert "Application shutdown complete" in docker("logs", NAME).stderr
        docker("start", NAME)
        wait_for_site()
        assert docker("ps", "-aq", "--filter", "name=^qfit-test-ws$").stdout == ""  # cleared by the next start
    finally:
        docker("rm", "-f", "qfit-test-ws", check=False)


def test_key_is_not_in_docker_inspect():
    logs = docker("logs", NAME)
    shown = docker("inspect", NAME).stdout + logs.stdout + logs.stderr
    assert "Application startup complete" in shown
    assert KEY not in shown and PASSCODE not in shown
