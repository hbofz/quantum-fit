"""Command line: qfit web serve."""
import argparse
import dataclasses
import os

ENV_KEEP = ("PATH", "HOME", "LANG", "TZ", "TMPDIR", "USER", "PASQAL_LOGIN_FILE", "PASQAL_PROJECT_ID")


def restrict_environment() -> None:
    """Drop every variable outside a short allowlist, so proxies, credentials and Claude settings from the shell never
    reach the agent session or the tools it starts."""
    for k in list(os.environ):
        if k not in ENV_KEEP and not k.startswith(("LC_", "QFIT_")):
            del os.environ[k]


LOOPBACK = ("127.0.0.1", "::1")


def drop_web_secrets() -> None:
    """The agent SDK passes the whole environment to Claude Code, so the web passcode, secret and own-key access code
    leave it once read."""
    for k in ("QFIT_PASSCODE", "QFIT_SECRET", "QFIT_KEY_CODE"):
        os.environ.pop(k, None)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="qfit", description="Quantum Fit: plain-language problems on Pasqal's "
                                                              "neutral-atom emulators.")
    sub = parser.add_subparsers(dest="command", required=True)
    web = sub.add_parser("web", help="serve the web app")
    web_sub = web.add_subparsers(dest="web_command", required=True)
    serve = web_sub.add_parser("serve", help="serve the web app on a loopback address")
    serve.add_argument("--port", type=int, default=8470)
    serve.add_argument("--host", default="127.0.0.1", help="127.0.0.1 or ::1; put a reverse proxy in front to share it")
    args = parser.parse_args(argv)
    if args.host not in LOOPBACK:
        raise SystemExit(f"error: web serve binds only to {' or '.join(LOOPBACK)}; put a reverse proxy in front to "
                         "share it")
    restrict_environment()

    import uvicorn

    from qfit.web.app import create_app
    from qfit.web.guard import load_settings
    try:
        settings = load_settings()
    except RuntimeError as e:
        raise SystemExit(f"error: {e}") from None
    finally:
        drop_web_secrets()
    host = f"[{args.host}]" if ":" in args.host else args.host
    settings = dataclasses.replace(settings, self_url=f"http://{host}:{args.port}")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
