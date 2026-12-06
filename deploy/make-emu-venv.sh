#!/usr/bin/env bash
# Build the environment that runs Pasqal's emu-sv and emu-mps (qfit/quantum/emu_runner.py) with
# exact pins and the CPU build of torch, check it end to end, then swap it into place. A failed build
# leaves the working environment untouched. Run a rebuild while no quantum run is live.
#
#   deploy/make-emu-venv.sh [VENV]
#     VENV: where the environment lives (default ~/.local/share/qfit/emu-venv, never under /tmp)
#
# Prints the environment's Python path on success, which is the value for QFIT_EMU_PYTHON.
set -euo pipefail

TORCH=torch==2.15.0
PINS=(pulser==1.10.0 pulser-core==1.10.0 pulser-simulation==1.10.0 emu-base==2.10.1 emu-sv==2.10.1
  emu-mps==2.10.1 "$TORCH" numpy==2.5.4 scipy==1.18.1)
SHOTS=200

root=$(cd "$(dirname "$0")/.." && pwd)
venv=$(realpath -m "${1:-$HOME/.local/share/qfit/emu-venv}")
if [[ $venv == /tmp || $venv == /tmp/* ]]; then
  echo "refusing $venv: /tmp can be memory-backed or cleared on reboot, choose a path on disk" >&2
  exit 1
fi
new="$venv.new"
py="$new/bin/python"
export PATH="$HOME/.local/bin:$PATH"
export OMP_NUM_THREADS=${OMP_NUM_THREADS:-3} MKL_NUM_THREADS=${MKL_NUM_THREADS:-3} OPENBLAS_NUM_THREADS=${OPENBLAS_NUM_THREADS:-3}

mkdir -p "$(dirname "$venv")"
uv venv --clear --python 3.12 "$new"
# torch first from PyTorch's CPU index: PyPI's Linux torch pulls CUDA and several GB of nvidia packages
uv pip install --python "$py" --index-url https://download.pytorch.org/whl/cpu "$TORCH"
uv pip install --python "$py" "${PINS[@]}"

"$py" -I - <<'EOF'
import importlib.metadata, sys
import torch
nvidia = sorted(d.metadata["Name"] for d in importlib.metadata.distributions() if d.metadata["Name"].lower().startswith("nvidia"))
if torch.version.cuda is not None or nvidia:
    sys.exit(f"torch is not the CPU build: cuda={torch.version.cuda}, nvidia packages={nvidia}")
EOF

# three atoms 6 um apart in a line on AnalogDevice, one global pulse, built by this environment's pulser
request=$("$py" -I - "$SHOTS" <<'EOF'
import json, sys
from pulser import Pulse, Register, Sequence
from pulser.devices import AnalogDevice
register = Register.from_coordinates([(0, 0), (6, 0), (12, 0)], prefix="q")
seq = Sequence(register, AnalogDevice)
seq.declare_channel("ryd", "rydberg_global")
seq.add(Pulse.ConstantPulse(1000, 3.0, 0.0, 0.0), "ryd")
print(json.dumps({"sequence": seq.to_abstract_repr(), "emulator": "sv", "shots": int(sys.argv[1])}))
EOF
)
result=$(printf '%s' "$request" | "$py" -I "$root/qfit/quantum/emu_runner.py" | tail -n 1)
"$py" -I - "$SHOTS" "$result" <<'EOF'
import json, sys
shots, out = int(sys.argv[1]), json.loads(sys.argv[2])
if sum(out["counts"].values()) != shots:
    sys.exit(f"the emu-sv check returned {out} instead of {shots} shots")
print(f"emu-sv check passed: {out}", file=sys.stderr)
EOF

touch "$new/.qfit-ok"
rm -rf "$venv.old"
if [[ -e $venv ]]; then
  mv "$venv" "$venv.old"
fi
mv "$new" "$venv"
rm -rf "$venv.old"
echo "$venv/bin/python"
