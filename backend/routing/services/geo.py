"""
Great-circle geometry helpers for route sampling.

Design rules this module follows:

* Coordinates are always ``(longitude, latitude)`` and GeoJSON order is
  ``[lng, lat]`` (docs/04 4.4). SRID 4326 is assumed for every value that
  reaches persistence; ``routing.services.route_service`` is the only place that
  builds GeoDjango geometry objects.
* Cumulative distance uses the haversine formula on the WGS84 mean earth radius
  (docs/01 requires miles).
* Checkpoint positions are placed by *distance along the line*, never by vertex
  index, so unevenly spaced vertices are handled correctly (docs/06 6.2).

Why ``float`` appears at all: ``math.sin``/``math.cos``/``math.asin`` only
accept binary floats, so the trigonometry itself cannot be done in ``Decimal``.
That is acceptable because these values are geometry, not risk thresholds:
no boundary classification depends on them. Results are converted to ``Decimal``
immediately, and callers quantize at the persistence boundary
(``quantize_miles``) so stored values are deterministic.

No Django, database, model or network dependency lives in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import math

#: IUGG mean earth radius in kilometres (the WGS84 mean radius).
EARTH_RADIUS_KM = Decimal("6371.0088")

#: One international mile, exactly, in kilometres.
KM_PER_MILE = Decimal("1.609344")

#: ``EARTH_RADIUS_KM / KM_PER_MILE`` written out to full working precision.
EARTH_RADIUS_MILES = Decimal("3958.7613338105464")

#: Precision used for stored mileage (matches ``RouteOption.distance_miles``).
MILE_EXPONENT = Decimal("0.001")

#: ~0.11 m at the equator; matches a typical 6 dp GeoJSON coordinate.
COORDINATE_EXPONENT = Decimal("0.000001")

LNG_RANGE = (Decimal("-180"), Decimal("180"))
LAT_RANGE = (Decimal("-90"), Decimal("90"))

#: A single ``[lng, lat]`` position.
Coordinate = tuple[float, float]


class GeometryError(ValueError):
    """Raised when a geometry cannot be measured or sampled."""


def quantize_miles(value: Decimal, exponent: Decimal = MILE_EXPONENT) -> Decimal:
    """Round mileage half-up for storage or display."""
    return Decimal(value).quantize(exponent, rounding=ROUND_HALF_UP)


def quantize_coordinate(value: float, exponent: Decimal = COORDINATE_EXPONENT) -> float:
    """Round a longitude/latitude half-up, returning a ``float``."""
    return float(Decimal(repr(value)).quantize(exponent, rounding=ROUND_HALF_UP))


def _to_decimal(value: object, label: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise GeometryError(f"{label} must be a number, got {value!r}")
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise GeometryError(f"{label} must be finite, got {value!r}")
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except Exception:
            raise GeometryError(f"{label} must be a number, got {value!r}") from None
    raise GeometryError(f"{label} must be a number, got {value!r}")


def validate_coordinate(coordinate: object, label: str = "coordinate") -> Coordinate:
    """Return ``(lng, lat)`` as floats, rejecting out-of-range or missing parts."""
    if coordinate is None:
        raise GeometryError(f"{label} is missing")
    if isinstance(coordinate, dict):
        try:
            raw = (coordinate["lng"], coordinate["lat"])
        except KeyError:
            raise GeometryError(
                f"{label} object must carry 'lng' and 'lat'"
            ) from None
    else:
        try:
            parts = tuple(coordinate)
        except TypeError:
            raise GeometryError(f"{label} must be a [lng, lat] pair") from None
        if len(parts) < 2:
            raise GeometryError(f"{label} must be a [lng, lat] pair, got {len(parts)} value(s)")
        # Ignore any elevation component.
        raw = (parts[0], parts[1])

    lng = _to_decimal(raw[0], f"{label} longitude")
    lat = _to_decimal(raw[1], f"{label} latitude")
    if not LNG_RANGE[0] <= lng <= LNG_RANGE[1]:
        raise GeometryError(f"{label} longitude {lng} is outside -180..180")
    if not LAT_RANGE[0] <= lat <= LAT_RANGE[1]:
        raise GeometryError(f"{label} latitude {lat} is outside -90..90")
    return float(lng), float(lat)


def validate_sequence(coordinates: object, minimum: int = 2) -> tuple[Coordinate, ...]:
    """Validate a full ``[lng, lat]`` sequence and return it as tuples."""
    if coordinates is None:
        raise GeometryError("route coordinates are missing")
    try:
        items = list(coordinates)
    except TypeError:
        raise GeometryError("route coordinates must be an iterable of [lng, lat] pairs") from None
    if len(items) < minimum:
        raise GeometryError(
            f"a measured route needs at least {minimum} coordinates, got {len(items)}"
        )
    return tuple(validate_coordinate(item, f"coordinate {index}") for index, item in enumerate(items))


def _is_pair(value: object) -> bool:
    """True when ``value`` looks like one ``[lng, lat]`` (or ``[lng, lat, z]``)."""
    return (
        isinstance(value, (tuple, list))
        and len(value) >= 2
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
    )


def coordinate_sequence(geometry: object) -> tuple[Coordinate, ...]:
    """Extract an ordered ``[(lng, lat), ...]`` list from a geometry-ish object.

    Accepts GeoDjango ``LineString``/``MultiLineString``, anything exposing
    ``coords`` or ``geoms``, or a plain sequence of pairs. Multi-part geometries
    are flattened in order so a route split across segments is still measured as
    one continuous line.
    """
    if geometry is None:
        raise GeometryError("route geometry is missing")

    # Plain sequences first: strings are iterable but never a geometry.
    if isinstance(geometry, (str, bytes, dict)):
        if isinstance(geometry, dict):
            if geometry.get("type") == "LineString" and "coordinates" in geometry:
                return validate_sequence(geometry["coordinates"])
            if geometry.get("type") == "MultiLineString" and "coordinates" in geometry:
                return tuple(
                    part
                    for line in geometry["coordinates"]
                    for part in validate_sequence(line, minimum=2)
                )
        raise GeometryError("route geometry must be a line string or a coordinate sequence")

    # A multi-part geometry exposes either ``geoms`` (older GeoDjango) or a
    # nested ``coords`` tuple (current GeoDjango), and is iterable.
    geoms = getattr(geometry, "geoms", None)
    if geoms is not None:
        parts: list[Coordinate] = []
        for sub in geoms:
            parts.extend(coordinate_sequence(sub))
        # Consecutive duplicates at join boundaries are kept: they simply
        # contribute zero length.
        return validate_sequence(parts)

    coords = getattr(geometry, "coords", None)
    if coords is not None:
        if _is_pair(coords):
            raise GeometryError(
                "a single point is not a route line; at least two coordinates "
                "are required"
            )
        if coords and _is_pair(coords[0]):
            return validate_sequence(coords)
        # Multi-part line: ``coords`` is a sequence of per-part coordinate
        # tuples. Flatten in part order so the route stays one continuous line.
        parts = []
        for line in coords:
            parts.extend(validate_sequence(line, minimum=2))
        return validate_sequence(parts)

    if hasattr(geometry, "__iter__"):
        items = list(geometry)
        if items and hasattr(items[0], "coords"):
            parts = []
            for sub in items:
                parts.extend(coordinate_sequence(sub))
            return validate_sequence(parts)
        return validate_sequence(items)

    raise GeometryError(f"unsupported geometry type: {type(geometry).__name__}")


def haversine_miles(origin: Coordinate, destination: Coordinate) -> Decimal:
    """Great-circle distance in miles between two ``(lng, lat)`` points."""
    lng1, lat1 = validate_coordinate(origin, "origin")
    lng2, lat2 = validate_coordinate(destination, "destination")

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    central_angle = 2.0 * math.asin(math.sqrt(min(1.0, max(0.0, a))))
    return EARTH_RADIUS_MILES * Decimal(repr(central_angle))


@dataclass(frozen=True)
class GeometryProfile:
    """The measured form of a route line.

    ``cumulative_miles[i]`` is the haversine distance from the first vertex to
    vertex ``i``; ``cumulative_miles[0]`` is always ``0``.
    """

    coordinates: tuple[Coordinate, ...]
    cumulative_miles: tuple[Decimal, ...]
    segment_miles: tuple[Decimal, ...]

    @property
    def total_miles(self) -> Decimal:
        return self.cumulative_miles[-1]

    @property
    def vertex_count(self) -> int:
        return len(self.coordinates)

    def is_degenerate(self) -> bool:
        """True when every vertex sits on top of another (zero length line)."""
        return self.total_miles <= 0


def measure_geometry(geometry: object) -> GeometryProfile:
    """Flatten, validate and measure a route geometry.

    The original vertex list is preserved verbatim: nothing here resamples,
    smooths or trims the provider line (docs/06 6.2).
    """
    coordinates = coordinate_sequence(geometry)
    segment_miles: list[Decimal] = []
    cumulative: list[Decimal] = [Decimal("0")]
    for index in range(1, len(coordinates)):
        length = haversine_miles(coordinates[index - 1], coordinates[index])
        segment_miles.append(length)
        cumulative.append(cumulative[-1] + length)

    profile = GeometryProfile(
        coordinates=coordinates,
        cumulative_miles=tuple(cumulative),
        segment_miles=tuple(segment_miles),
    )
    if profile.is_degenerate():
        raise GeometryError(
            "route geometry has zero length; every coordinate is identical"
        )
    return profile


def _bisect_segment(cumulative: tuple[Decimal, ...], target: Decimal) -> int:
    """Index of the first vertex at or beyond ``target``."""
    low, high = 1, len(cumulative) - 1
    while low < high:
        mid = (low + high) // 2
        if cumulative[mid] < target:
            low = mid + 1
        else:
            high = mid
    return low


def coordinate_at_miles(
    profile: GeometryProfile,
    distance_miles: object,
) -> Coordinate:
    """Interpolate the position ``distance_miles`` along the line.

    Placement is by distance, so a checkpoint that falls between two widely
    spaced vertices is positioned proportionally rather than snapping to the
    next vertex index. Linear interpolation between neighbouring vertices is
    used; over the short spans between route vertices the difference from a
    true great-circle interpolation is far below the 6 dp coordinate
    precision, and monotonicity of cumulative distance is preserved exactly.
    """
    target = _to_decimal(distance_miles, "distance_miles")
    if target < 0:
        raise GeometryError(f"distance along the route cannot be negative, got {target}")

    coordinates = profile.coordinates
    # Endpoints are returned verbatim, without coordinate rounding: the origin
    # and destination checkpoints must sit exactly on the provider's own end
    # vertices so a trip never drifts a few centimetres off its stated line.
    if target <= 0:
        return coordinates[0]
    if target >= profile.total_miles:
        return coordinates[-1]

    end = _bisect_segment(profile.cumulative_miles, target)
    start = end - 1
    span = profile.cumulative_miles[end] - profile.cumulative_miles[start]
    lng1, lat1 = coordinates[start]
    lng2, lat2 = coordinates[end]
    if span <= 0:
        # Zero-length segment (duplicate vertices): take the later vertex.
        return quantize_coordinate(lng2), quantize_coordinate(lat2)

    fraction = (target - profile.cumulative_miles[start]) / span
    factor = float(fraction)
    lng = lng1 + (lng2 - lng1) * factor
    lat = lat1 + (lat2 - lat1) * factor
    return quantize_coordinate(lng), quantize_coordinate(lat)


def fraction_along(profile: GeometryProfile, distance_miles: object) -> Decimal:
    """Ratio of ``distance_miles`` to the total geometry length, 0..1."""
    target = _to_decimal(distance_miles, "distance_miles")
    total = profile.total_miles
    if total <= 0:  # pragma: no cover - measure_geometry rejects this
        raise GeometryError("cannot compute a fraction of a zero-length geometry")
    if target <= 0:
        return Decimal("0")
    if target >= total:
        return Decimal("1")
    return target / total


def geojson_linestring(coordinates: tuple[Coordinate, ...]) -> dict:
    """GeoJSON ``LineString`` with ``[lng, lat]`` ordering (docs/04 4.4)."""
    return {
        "type": "LineString",
        "coordinates": [[lng, lat] for lng, lat in coordinates],
    }
