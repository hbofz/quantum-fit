#!/usr/bin/env bash
# With no argument, serve the site. save-key and passcode go to settings.py instead.
set -euo pipefail
: "${QFIT_DATA:?set it to the folder the volume is mounted at}"

export HOME="$QFIT_DATA/home" QFIT_RUNS="$QFIT_DATA/runs" QFIT_EMU_PYTHON=/opt/emu-venv/bin/python
install -d -o qfit -g qfit "$HOME" "$HOME/.cache" "$QFIT_RUNS"
as_qfit=(setpriv --reuid qfit --regid qfit --init-groups)

if (($#)); then
  exec "${as_qfit[@]}" python docker/app/settings.py "$@"
fi

# the server drops PLAYWRIGHT_BROWSERS_PATH, so Playwright looks in its default folder
ln -sfn /opt/browsers "$HOME/.cache/ms-playwright"

gid=$(stat -c %g /var/run/docker.sock)
getent group "$gid" >/dev/null || groupadd --gid "$gid" docker-host
usermod -aG "$gid" qfit

# The server listens on loopback only, which a published port cannot reach. setsid puts the relay and the process it
# forks for each connection in a group of their own.
setsid socat TCP-LISTEN:8480,fork,reuseaddr TCP:127.0.0.1:8470 &
relay=$!
"${as_qfit[@]}" qfit web serve &
server=$!

# The server waits for open connections before it closes its sessions and removes their containers, and an open page
# holds one for as long as it is open. Ending the relay first lets it finish before Docker loses patience.
stop() {
  kill -- "-$relay" || true
  kill "$server" || true
}
trap stop TERM INT

code=0
wait "$server" || code=$?
if ((code > 128)) && kill -0 "$server" 2>/dev/null; then  # the signal cut the wait short
  code=0
  wait "$server" || code=$?
fi
exit "$code"
