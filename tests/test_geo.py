from qfit.geo import to_local_km


def test_local_km_axes():
    (x, y), = to_local_km([(45.0 + 1 / 111.2, 5.0)], origin=(45.0, 5.0))
    assert abs(x) < 1e-6 and abs(y - 1.0) < 0.01
