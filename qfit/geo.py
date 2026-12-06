from math import cos, radians

EARTH_RADIUS_KM = 6371.0


def to_local_km(
    points: list[tuple[float, float]], origin: tuple[float, float]
) -> list[tuple[float, float]]:
    """Equirectangular projection about origin: (lat, lon) -> (x east, y north) in km."""
    lat0, lon0 = origin
    k = EARTH_RADIUS_KM * radians(1)
    c = cos(radians(lat0))
    return [((lon - lon0) * k * c, (lat - lat0) * k) for lat, lon in points]
