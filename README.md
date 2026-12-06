# Quantum Fit

Pasqal builds neutral-atom quantum processors, which natively encode the (weighted) maximum independent set problem. Quantum Fit is a harness that lets a language-model agent take a plain-language question and its data, find the part that has that shape, and run it on Pasqal's emulators next to a classical reference solve. When nothing in the problem fits, the agent says so plainly and solves it classically.

A classical solve always runs alongside the quantum one. It is the reference that checks the quantum result, and at the sizes today's emulators handle, a classical solver finds the exact answer quickly. Quantum Fit is a way to try the hardware honestly on real problems, not a quantum-advantage result.

![A finished session: the agent's answer on the left and the map it published on the right](docs/workspace.png)

A finished session on the franchise territories sample.

![How a session runs: the person's question goes to the agent, which works in a sandboxed computer, runs quantum jobs and publishes what the person sees](docs/architecture.png)

## Install

You need Linux with Docker, Python 3.12 with [uv](https://docs.astral.sh/uv/), and Node.js with npm.

```bash
git clone https://github.com/hbofz/quantum-fit.git
cd quantum-fit
uv sync
(cd web && npm ci && npm run build)
uv run playwright install chromium
```

The agent works in a Docker container built from `docker/workspace/`. The image is about 4 GB and takes several minutes to build. The server builds it on its first start, or you can build it ahead of time:

```bash
uv run python -c "from qfit.agent.container import ensure_image; ensure_image()"
```

Two optional steps make the site complete. `deploy/make-emu-venv.sh` builds a separate environment with Pasqal's emu-sv and emu-mps emulators in `~/.local/share/qfit/emu-venv` and prints its Python path; without it, quantum runs on the server fall back to QuTiP. If you build it somewhere else, pass that Python to the server as an environment variable (it is not read from the settings file below):

```bash
export QFIT_EMU_PYTHON=/path/to/emu-venv/bin/python
```

The other step, `deploy/fetch-basemap.sh`, downloads a low-zoom world basemap (up to about 1.2 GB) into `data/basemap/`, which published maps draw on.

## Configuration

The server reads its settings from `~/.config/qfit/env` (mode 600), one `NAME=value` per line, and the process environment overrides the file.

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | the key the site's own sessions run on |
| `QFIT_PASSCODE` | the passcode for the shared demo, at least 16 characters |
| `QFIT_SECRET` | signs the login cookie, at least 32 bytes of hex (`openssl rand -hex 32`) |
| `QFIT_LIVE` | `off` stops new sessions; finished ones can still be read |
| `QFIT_USD` | the most the site's own key may spend across every session, in US dollars (default 150) |
| `QFIT_MAX_JOBS` | the most Pasqal cloud emulator jobs the site may send (default 50; 0 turns the cloud off) |
| `QFIT_KEY_CODE` | an access code that lets people sign in with their own Anthropic key; unset turns that door off |
| `QFIT_RUNS` | where sessions are stored (default `runs`) |

Cloud emulator jobs also need a Pasqal cloud account: set `PASQAL_PROJECT_ID` in the environment that starts the server, and put the username and password on two lines of `~/.config/pasqal/login` (mode 600), or point `PASQAL_LOGIN_FILE` at another file.

## Running

```bash
uv run qfit web serve --port 8470
```

The server listens on 127.0.0.1 only. Put a reverse proxy in front of it to share it. Every session gets its own network-less container and a spending limit, and the server refuses new sessions once the site's total budget is used.

## Tests

```bash
uv run pytest -q
(cd web && npm test)
(cd web && npx playwright install chromium && npm run e2e)
```

The Python suite takes about 5 minutes. It skips the tests that need the emulator environment unless `QFIT_EMU_PYTHON` is set (they add about 15 minutes), the screenshot tests until the client is built and Chromium is installed, and the portfolio tests until its prices have been fetched. The end-to-end tests build the client and start their own server with live sessions off, on port 8475 unless `QFIT_E2E_PORT` names another.

Playwright comes from both PyPI and npm. The two packages are pinned to the same version today, so the second `playwright install` finds Chromium already in place; it stays in the steps for when the pins drift apart and need different browser builds.

## Layout

- `qfit/agent/`: the agent session, its tools, the workspace container, quantum runs, publishing, and the prompts and playbooks in `prompts/` and `skills/`
- `qfit/quantum/`: problem files, atom placement, pulse sequences, local and cloud emulators, and the measured limits in `emu_sweep_results.json`
- `qfit/web/`: the web app, login and spending limits, the session store and event stream, and screenshots of outputs
- `web/`: the React client
- `docker/workspace/`: the agent's container image; the server tags it by a hash of these files
- `docs/reference/`: the guide to what Pasqal's machines can and cannot solve, which the agent reads in its workspace
- `samples/`: the sample problems offered on the home page
- `scripts/fetch_portfolio_prices.py`: downloads the portfolio sample's prices
- `deploy/`: the emulator environment and basemap scripts
- `tests/`: the Python test suite

## Samples

The home page offers four sample problems, each a `sample.toml` with its data files beside it.

- **Franchise territories**: sixteen towns in the English Midlands, with positions from [GeoNames](https://www.geonames.org/) (CC BY 4.0).
- **Ground station passes**: Sentinel satellite passes over three ground stations, computed with Skyfield from public orbital elements published by CelesTrak.
- **Solar farms**: consented, unbuilt solar farms in Buckinghamshire from the UK Renewable Energy Planning Database (DESNZ), under the Open Government Licence. Contains public sector information licensed under the Open Government Licence v3.0.
- **Stock portfolio**: two years of adjusted daily closes for sixteen US stocks. The prices are not included. Run `uv run python scripts/fetch_portfolio_prices.py` to download them from Yahoo Finance into `samples/portfolio/daily_closes.csv`; until then the sample is left off the home page. Yahoo recomputes adjusted closes after each dividend or split, so a later download differs slightly from the one the sample was written against, by up to about 1% on some days.

## Limits

Nothing runs on a quantum processor. Every quantum run goes to an emulator, and the FRESNEL step only checks whether the register and pulse would meet that device's published limits.

Item values go in through local detuning, a per-atom control that the emulators support and no current Pasqal processor offers. A weighted run is therefore never native to today's hardware.

The size limits and timings in `qfit/quantum/emu_sweep_results.json` were measured on one 4-core server. To measure them on your own machine, run the sweep with the emulator environment's Python and a fresh results file, then copy the new figures into the constants that cite that file in `qfit/agent/quantum_runs.py` and `qfit/quantum/placement.py`. The sweep stops starting new runs after four hours.

```bash
uv run python -m qfit.quantum.emu_sweep --python ~/.local/share/qfit/emu-venv/bin/python --out sweep.json
```

Each session may spend at most US$6 on Claude Opus 5.5 (`claude-opus-5-5`), whether it runs on the site's key or a person's own.

A published HTML output runs in a sandboxed frame with no network access, but a page can still navigate the frame to another site. Treat pages published from untrusted inputs with care.

## Notes

- Sessions spend real money: each one runs Claude on the Anthropic API, and cloud emulator jobs use Pasqal credit. The spending limits above apply to the site's own key; people on their own key pay for their own sessions.
- AI was utilized in the development of this project.

## History

This repository is a clean rebuild of the original development repository, published as a single commit. The development history is kept in a private archive.

## Citation

```bibtex
@misc{azzam2026harness,
  title  = {Building a harness for quantum agents: from a plain-language problem to a neutral-atom processor},
  author = {Azzam, Hamzah and Haydock, Michael P.},
  year   = {2026},
  url    = {https://github.com/hbofz/quantum-fit}
}
```

## Licence

Apache 2.0
