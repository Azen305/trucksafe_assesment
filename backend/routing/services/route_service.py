"""
Route normalisation: provider payload -> geometry, checkpoints and ETAs.

This is the composition layer described in docs/03 3.3 steps 4-7. It performs no
network I/O: the routing provider adapter (Stage 4) hands it a normalised
``ProviderRoute`` and it returns everything the persistence layer needs.

Responsibilities, and deliberately *no* others:

* validate and preserve the original route geometry (SRID 4326, ``[lng, lat]``),
* place checkpoints by distance along that geometry,
* estimate an arrival time for each checkpoint,
* assemble ``risk_engine`` inputs so the risk engine can do all classification,
  scoring and ranking (no risk logic lives here - docs/07 owns it).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.gis.geos import LineString, Point

from ..enums import CheckpointKind
from .arrival_time_service import (
    ArrivalTimeError,
    SegmentTiming,
    estimate_arrival_times,
    route_arrival_time,
)
from .checkpoint_service import (
    CheckpointPlacement,
    generate_checkpoints,
    to_checkpoint_scores,
    validate_interval,
)
from .geo import GeometryError, measure_geometry, quantize_miles

#: A provider distance this far from the measured geometry length is reported as
#: a warning rather than silently rescaled.
GEOMETRY_MISMATCH_WARNING = Decimal("0.05")

#: Reporting precision for the mismatch percentage in route diagnostics.
MILE_PERCENT_EXPONENT = Decimal("0.01")

#: Unique per trip; mirrors ``RouteOption.route_index`` constraints.
MIN_ROUTE_INDEX = 1
MAX_ROUTE_INDEX = 999


class RoutePlanningError(ValueError):
    """Raised when a provider route cannot be normalised.

    Geometry and arrival-time failures are reported through this one type so the
    API layer has a single thing to turn into a 4xx; the underlying error stays
    available as ``__cause__``.
    """


def _as_decimal(value: object, label: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise RoutePlanningError(f"{label} is required")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception:
        raise RoutePlanningError(f"{label} is not a number: {value!r}") from None
    return result


@dataclass(frozen=True)
class ProviderRoute:
    """The routing-provider contract (docs/02 2.4).

    ``segment_timings`` is optional: when present it carries the provider's own
    cumulative duration milestones and unlocks the preferred ETA method.
    """

    provider: str
    route_index: int
    coordinates: tuple[tuple[float, float], ...]
    distance_miles: Decimal
    duration_seconds: int
    provider_route_id: str = ""
    segment_timings: tuple[SegmentTiming, ...] = ()

    @classmethod
    def parse(cls, raw: object) -> "ProviderRoute":
        """Build from a mapping or return an existing instance unchanged."""
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            raise RoutePlanningError(
                f"a provider route must be a mapping, got {type(raw).__name__}"
            )
        for required in ("coordinates", "distance_miles", "duration_seconds"):
            if required not in raw:
                raise RoutePlanningError(f"provider route is missing '{required}'")

        timings = tuple(
            SegmentTiming.parse(item) for item in raw.get("segment_timings") or ()
        )
        return cls(
            provider=str(raw.get("provider") or "here"),
            route_index=int(raw.get("route_index") or 0),
            coordinates=tuple(raw["coordinates"]),
            distance_miles=_as_decimal(raw["distance_miles"], "distance_miles"),
            duration_seconds=int(raw["duration_seconds"]),
            provider_route_id=str(raw.get("provider_route_id") or ""),
            segment_timings=timings,
        )


@dataclass(frozen=True)
class PlannedCheckpoint:
    """One model-ready checkpoint row's worth of data."""

    sequence: int
    kind: str
    point: Point
    distance_from_origin_miles: Decimal
    estimated_arrival_at: datetime
    elapsed_seconds: int
    arrival_time_method: str
    owns_segment: bool
    note: str = ""

    @property
    def longitude(self) -> float:
        return self.point.x

    @property
    def latitude(self) -> float:
        return self.point.y


@dataclass(frozen=True)
class PlannedRoute:
    """A normalised alternative, ready for weather sampling and persistence."""

    provider: str
    route_index: int
    provider_route_id: str
    geometry: LineString
    distance_miles: Decimal
    duration_seconds: int
    estimated_arrival_at: datetime
    arrival_time_method: str
    checkpoints: tuple[PlannedCheckpoint, ...]
    geometry_miles: Decimal
    #: The provider's own figure *before* it was normalized to 3 decimals, kept
    #: so a reviewer can tell a provider rounding artefact from a real geometry
    #: disagreement.
    provider_distance_miles: Decimal
    #: Signed percentage the measured line differs from the reported distance.
    #: Diagnostics only: it never feeds risk scoring or ranking.
    distance_mismatch_percent: Decimal
    warnings: tuple[str, ...] = ()

    @property
    def checkpoint_count(self) -> int:
        return len(self.checkpoints)

    def distance_diagnostics(self) -> dict:
        """The provider-vs-geometry reconciliation, for logs and API responses.

        A large discrepancy must stay *visible* rather than quietly becoming a
        normal route, so both figures travel with the plan instead of only the
        sentence in ``warnings``.
        """
        return {
            "provider_distance_miles": str(self.provider_distance_miles),
            "normalized_distance_miles": str(self.distance_miles),
            "measured_geometry_miles": str(self.geometry_miles),
            "mismatch_percent": str(self.distance_mismatch_percent),
            "geometry_vertex_count": len(self.geometry.coords),
            "threshold_percent": str(GEOMETRY_MISMATCH_WARNING * Decimal("100")),
            "exceeds_warning_threshold": abs(self.distance_mismatch_percent)
            > GEOMETRY_MISMATCH_WARNING * Decimal("100"),
        }

    @property
    def interval_checkpoint_count(self) -> int:
        """Counted interval samples, excluding the origin sample."""
        return sum(1 for row in self.checkpoints if row.kind == CheckpointKind.INTERVAL)

    @property
    def destination(self) -> PlannedCheckpoint:
        return self.checkpoints[-1]

    @property
    def origin(self) -> PlannedCheckpoint | None:
        for row in self.checkpoints:
            if row.kind == CheckpointKind.ORIGIN:
                return row
        return None

    def checkpoint_by_sequence(self, sequence: int) -> PlannedCheckpoint:
        for row in self.checkpoints:
            if row.sequence == sequence:
                return row
        raise KeyError(sequence)

    def geojson(self) -> dict:
        """GeoJSON ``LineString`` with ``[lng, lat]`` ordering."""
        return {
            "type": "LineString",
            "coordinates": [[lng, lat] for lng, lat in self.geometry.coords],
        }

    def to_checkpoint_scores(self, risks) -> list:
        """Hand the risk engine exactly the inputs ``score_route`` expects."""
        return to_checkpoint_scores(self.checkpoints, risks)


def _build_geometry(coordinates: tuple[tuple[float, float], ...]) -> LineString:
    """Preserve the provider line verbatim as an SRID 4326 ``LineString``."""
    geometry = LineString(*[(lng, lat) for lng, lat in coordinates], srid=4326)
    return geometry


def plan_route(
    provider_route: ProviderRoute | dict,
    departure_at: datetime,
    interval_miles: object,
    include_origin: bool = True,
) -> PlannedRoute:
    """Normalise one provider alternative into checkpoints plus ETAs."""
    route = ProviderRoute.parse(provider_route)
    interval = validate_interval(interval_miles)

    if not MIN_ROUTE_INDEX <= route.route_index <= MAX_ROUTE_INDEX:
        raise RoutePlanningError(
            f"route_index must be between {MIN_ROUTE_INDEX} and {MAX_ROUTE_INDEX}, "
            f"got {route.route_index}"
        )
    if route.distance_miles <= 0:
        raise RoutePlanningError(
            f"route distance must be greater than zero, got {route.distance_miles}"
        )
    if route.duration_seconds <= 0:
        raise RoutePlanningError(
            f"route duration must be greater than zero, got {route.duration_seconds}"
        )

    # The provider may return more digits than the mileage fields store. One
    # normalized figure is then shared by the checkpoints, the arrival times,
    # the risk engine and persistence, so nothing can disagree about where the
    # route actually ends.
    distance_miles = quantize_miles(route.distance_miles)
    if distance_miles <= 0:
        raise RoutePlanningError(
            f"route distance {route.distance_miles} rounds to zero at stored "
            f"mileage precision"
        )

    try:
        profile = measure_geometry(route.coordinates)
        placements: tuple[CheckpointPlacement, ...] = generate_checkpoints(
            profile, distance_miles, interval, include_origin=include_origin
        )
        timing = estimate_arrival_times(
            departure_at,
            distance_miles,
            route.duration_seconds,
            placements,
            segment_timings=route.segment_timings,
        )
    except (GeometryError, ArrivalTimeError) as error:
        raise RoutePlanningError(
            f"route {route.route_index} could not be sampled: {error}"
        ) from error

    geometry = _build_geometry(profile.coordinates)
    estimates = timing.by_sequence
    checkpoints = tuple(
        PlannedCheckpoint(
            sequence=placement.sequence,
            kind=placement.kind,
            # GeoDjango constructs points as Point(longitude, latitude).
            point=Point(placement.longitude, placement.latitude, srid=4326),
            distance_from_origin_miles=placement.distance_from_origin_miles,
            estimated_arrival_at=estimates[placement.sequence].estimated_arrival_at,
            elapsed_seconds=estimates[placement.sequence].elapsed_seconds,
            arrival_time_method=timing.method,
            owns_segment=placement.owns_segment,
            note=estimates[placement.sequence].note,
        )
        for placement in placements
    )

    warnings = _route_warnings(distance_miles, profile, timing, placements)

    # Reported alongside the plan so the mismatch survives into the API response
    # even when a caller only forwards numbers and not prose.
    mismatch_percent = (
        (profile.total_miles - distance_miles) / distance_miles * Decimal("100")
    ).quantize(MILE_PERCENT_EXPONENT, rounding=ROUND_HALF_UP)
    if mismatch_percent == 0:
        # ``-0.00`` renders as a defect in an API response; a sub-hundredth
        # difference is honestly zero either way.
        mismatch_percent = Decimal("0.00")

    return PlannedRoute(
        provider=route.provider,
        route_index=route.route_index,
        provider_route_id=route.provider_route_id,
        geometry=geometry,
        distance_miles=distance_miles,
        duration_seconds=route.duration_seconds,
        estimated_arrival_at=route_arrival_time(departure_at, route.duration_seconds),
        arrival_time_method=timing.method,
        checkpoints=checkpoints,
        geometry_miles=profile.total_miles,
        provider_distance_miles=route.distance_miles,
        distance_mismatch_percent=mismatch_percent,
        warnings=warnings,
    )


def _route_warnings(
    route_miles: Decimal,
    profile,
    timing,
    placements: tuple[CheckpointPlacement, ...],
) -> tuple[str, ...]:
    """Everything a reviewer should know about how this route was derived."""
    warnings: list[str] = []

    difference = abs(profile.total_miles - route_miles) / route_miles
    if difference > GEOMETRY_MISMATCH_WARNING:
        warnings.append(
            f"Provider distance ({route_miles} mi) differs from the "
            f"measured geometry length ({profile.total_miles.quantize(Decimal('0.001'))} mi) "
            f"by {difference * 100:.1f}%; checkpoint mileage follows the provider "
            f"distance and coordinates are scaled onto the geometry."
        )

    if timing.method == "distance_interpolation":
        reason = timing.fallback_reason or "no provider segment durations were available"
        warnings.append(
            f"Arrival times use distance interpolation because {reason}; the "
            f"constant-speed assumption is an estimate."
        )

    notes = {row.note for row in timing.estimates if row.note}
    warnings.extend(sorted(notes))

    if len(placements) < 2:
        warnings.append("Route produced fewer than two checkpoints.")

    return tuple(warnings)


def plan_routes(
    provider_routes: object,
    departure_at: datetime,
    interval_miles: object,
    include_origin: bool = True,
) -> tuple[PlannedRoute, ...]:
    """Normalise every returned alternative.

    Fewer than three alternatives is normal and must be reported honestly by the
    caller (docs/06 6.1); nothing here invents extras.
    """
    if provider_routes is None:
        raise RoutePlanningError("no provider routes were supplied")
    routes = list(provider_routes)
    if not routes:
        raise RoutePlanningError("no provider routes were supplied")

    planned = [
        plan_route(
            route,
            departure_at,
            interval_miles,
            include_origin=include_origin,
        )
        for route in routes
    ]
    return tuple(planned)
