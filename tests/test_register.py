from types import SimpleNamespace

from qfit.quantum.register import BLOCKADE_UM, fresnel_check


def line(n, step_um):
    return SimpleNamespace(coords_um={f"s{i}": (i * step_um - (n - 1) * step_um / 2, 0.0) for i in range(n)})


def test_blockade_radius_value():
    assert 6.2 < BLOCKADE_UM < 6.6


def test_fresnel_check_reports_spacing_and_layout():
    reasons = fresnel_check(line(30, 2.3))
    assert reasons[-1] == "needs a custom trap layout"
    assert any("minimum distance" in r for r in reasons)


def test_fresnel_check_reports_pulse_limits():
    reasons = fresnel_check(line(4, 6.0))
    assert "pulse amplitude 12.57 rad/µs exceeds the 11.31 rad/µs maximum" in reasons
    assert "pulse detuning 125.66 rad/µs exceeds the 62.83 rad/µs maximum" in reasons
