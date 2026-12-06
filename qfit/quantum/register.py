"""The emulator device, the global pulse every register is driven by, and a check against FRESNEL's limits."""
import dataclasses
from functools import cache
from importlib import resources
from itertools import combinations
from math import dist, hypot

from pulser.devices import AnalogDevice, Device

# Emulator-only device: FRESNEL needs 5 µm spacing and a trap layout.
DEVICE = dataclasses.replace(
    AnalogDevice.to_virtual(), min_atom_distance=1.5, max_atom_num=80, requires_layout=False
)
DURATION_NS = 4000
OMEGA = [1e-9, 4.850055051963065, 12.566370614359172, 11.882582923954192, 1e-9]
DELTA = [-125.66370614359172, -23.735663070454464, 2.429518510655143, 13.330733571729787, 31.06390344878028]
BLOCKADE_UM = DEVICE.rydberg_blockade_radius(max(OMEGA))


class EmbeddingError(Exception):
    pass


@cache
def _fresnel() -> Device:
    text = resources.files("qfit.quantum").joinpath("fresnel_device.json").read_text()
    return Device.from_abstract_repr(text)


def fresnel_check(emb) -> list[str]:
    """Reasons a register (anything with coords_um, such as quantum.placement.Embedding) would not run on FRESNEL as
    is; layout is always needed."""
    dev = _fresnel()
    pts = list(emb.coords_um.values())
    reasons = []
    if len(pts) > 1:
        dmin = min(dist(p, q) for p, q in combinations(pts, 2))
        if dmin < dev.min_atom_distance:
            reasons.append(f"minimum distance {dmin:.2f} µm is below {dev.min_atom_distance} µm")
    if len(pts) > dev.max_atom_num:
        reasons.append(f"{len(pts)} atoms exceed the {dev.max_atom_num} atom limit")
    rmax = max((hypot(*p) for p in pts), default=0.0)
    if rmax > dev.max_radial_distance:
        reasons.append(f"radial distance {rmax:.1f} µm exceeds {dev.max_radial_distance} µm")
    ch = dev.channels["rydberg_global"]
    amp, det = max(OMEGA), max(map(abs, DELTA))
    if amp > ch.max_amp:
        reasons.append(f"pulse amplitude {amp:.2f} rad/µs exceeds the {ch.max_amp:.2f} rad/µs maximum")
    if det > ch.max_abs_detuning:
        reasons.append(f"pulse detuning {det:.2f} rad/µs exceeds the {ch.max_abs_detuning:.2f} rad/µs maximum")
    reasons.append("needs a custom trap layout")
    return reasons
