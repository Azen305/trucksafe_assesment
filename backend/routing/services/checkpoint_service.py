"""
Checkpoint generation along a measured route line (docs/06 6.2).

The route's *reported* distance (the routing provider's figure) is authoritative
for mileage, while the geometry is authoritative for shape. The two are
reconciled by proportional scaling, which guarantees the three properties the
risk engine depends on:

    * checkpoint distances are strictly monotonic,
    * no checkpoint ever exceeds ``route_miles``,
    * the destination checkpoint sits exactly at ``route_miles``,

so ``risk_engine.services.score_route`` can attribute every route mile to
exactly one segment with nothing left over.

``kind`` values are plain strings that match ``routing.enums.CheckpointKind``
so this module stays free of Django imports; ``test_checkpoint_service`` asserts
the two never drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Mapping, Sequence

from risk_engine.services import CheckpointRisk, CheckpointScore

from .geo import (
    GeometryError,
    GeometryProfile,
    coordinate_at_miles,
    measure_geometry,
    quantize_miles,
)

#: docs/04 4.4 - the only sampling intervals the product allows.
ALLOWED_INTERVAL_MILES: tuple[int, ...] = (10, 25, 50)

#: An interval checkpoint this close to the destination is replaced by the
#: destination endpoint instead of producing two near-identical samples.
DESTINATION_TOLERANCE_MILES = Decimal("0.001")

#: Stored mileage precision (matches ``RouteCheckpoint``/``RouteOption`` fields).
MILE_QUANTUM = Decimal("0.001")

KIND_ORIGIN = "origin"
KIND_INTERVAL = "interval"
KIND_DESTINATION = "destination"


@dataclass(frozen=True)
class CheckpointPlacement:
    """A sampled position along the route, ready for persistence and scoring."""

    sequence: int
    kind: str
    longitude: float
    latitude: float
    distance_from_origin_miles: Decimal
    #: The origin sample is informational: it must not own route mileage
    #: (docs/06 6.2, docs/07 7.6).
    owns_segment: bool

    @property
    def coordinate(self) -> tuple[float, float]:
        """``(lng, lat)`` in GeoJSON order."""
        return (self.longitude, self.latitude)

    @property
    def is_destination(self) -> bool:
        return self.kind == KIND_DESTINATION

    @property
    def is_origin(self) -> bool:
        return self.kind == KIND_ORIGIN


def validate_interval(interval_miles: object) -> int:
    """Accept only 10, 25 or 50 miles.

    Integers and exact numeric strings are allowed because the API layer may
    hand over a query-string value. Anything that would have to be silently
    truncated (``25.5``, ``True``) is rejected instead of guessed at.
    """
    if isinstance(interval_miles, bool):
        raise ValueError(
            f"checkpoint_interval_miles must be one of {ALLOWED_INTERVAL_MILES}, "
            f"got {interval_miles!r}"
        )
    if isinstance(interval_miles, int):
        value = interval_miles
    elif isinstance(interval_miles, str) and interval_miles.strip().isdigit():
        value = int(interval_miles.strip())
    else:
        raise ValueError(
            f"checkpoint_interval_miles must be one of {ALLOWED_INTERVAL_MILES}, "
            f"got {interval_miles!r}"
        )
    if value not in ALLOWED_INTERVAL_MILES:
        raise ValueError(
            f"checkpoint_interval_miles must be one of {ALLOWED_INTERVAL_MILES}, got {interval_miles!r}"
        )
    return value


def _positive_route_miles(route_miles: object) -> Decimal:
    if isinstance(route_miles, bool) or route_miles is None:
        raise ValueError("route distance must be a positive number")
    try:
        total = route_miles if isinstance(route_miles, Decimal) else Decimal(str(route_miles))
    except Exception:
        raise ValueError(f"route distance is not a number: {route_miles!r}") from None
    if total <= 0:
        raise ValueError(f"route distance must be greater than zero, got {total}")
    return total


def interval_distances(route_miles: Decimal, interval_miles: int) -> list[Decimal]:
    """Cumulative distances ``I, 2I, 3I, ...`` while strictly less than ``D``."""
    distances: list[Decimal] = []
    multiple = 1
    while True:
        distance = Decimal(interval_miles * multiple)
        if distance >= route_miles:
            break
        distances.append(distance)
        multiple += 1
    return distances


def generate_checkpoints(
    profile: GeometryProfile,
    route_miles: object,
    interval_miles: object,
    include_origin: bool = True,
) -> tuple[CheckpointPlacement, ...]:
    """Place checkpoints every ``interval_miles`` plus the destination endpoint.

    Sequence 0 is the origin sample when included, then the remaining
    checkpoints continue contiguously in distance order, with the destination
    always last. ``kind`` - not the sequence number - is what identifies an
    origin, so excluding the origin never renumbers anything semantically.

    ``route_miles`` is normalized to stored mileage precision first, so the
    destination checkpoint equals the route distance that will be persisted and
    rounding can never push it past the route end.
    """
    if not isinstance(profile, GeometryProfile):
        raise GeometryError("generate_checkpoints expects a measured GeometryProfile")
    total = quantize_miles(_positive_route_miles(route_miles))
    if total <= 0:
        # e.g. a 0.0004 mile "route": it cannot be stored or sampled honestly.
        raise ValueError(
            f"route distance {route_miles} rounds to zero at stored mileage "
            f"precision and cannot be sampled"
        )
    interval = validate_interval(interval_miles)

    planned = interval_distances(total, interval)
    if planned and total - planned[-1] <= DESTINATION_TOLERANCE_MILES:
        # The final interval sample effectively *is* the destination; keep only
        # the destination so no mileage sliver is left unattributed.
        planned.pop()

    steps: list[tuple[str, Decimal]] = []
    if include_origin:
        steps.append((KIND_ORIGIN, Decimal("0")))
    steps.extend((KIND_INTERVAL, distance) for distance in planned)
    steps.append((KIND_DESTINATION, total))

    first_sequence = 0
    geometry_total = profile.total_miles
    # Provider mile -> geometry mile. Equal when the provider distance matches
    # the measured line, which is the normal case within measurement error.
    scale = geometry_total / total

    placements: list[CheckpointPlacement] = []
    previous_distance: Decimal | None = None
    for offset, (kind, distance) in enumerate(steps):
        if previous_distance is not None and distance <= previous_distance:
            # Unreachable with the construction above, but a violation must never
            # be written to the database as two checkpoints on one sequence.
            raise GeometryError(
                f"checkpoint distances are not monotonic at {kind} mile {distance}"
            )
        previous_distance = distance

        geometry_miles = distance * scale
        longitude, latitude = coordinate_at_miles(profile, geometry_miles)
        placements.append(
            CheckpointPlacement(
                sequence=first_sequence + offset,
                kind=kind,
                longitude=longitude,
                latitude=latitude,
                distance_from_origin_miles=quantize_miles(distance),
                owns_segment=kind != KIND_ORIGIN,
            )
        )

    _assert_invariants(placements, total, interval)
    return tuple(placements)


def _assert_invariants(
    placements: Sequence[CheckpointPlacement],
    route_miles: Decimal,
    interval_miles: int,
) -> None:
    """Fail loudly rather than persisting a broken sampling."""
    if not placements:
        raise GeometryError("checkpoint generation produced no checkpoints")

    sequences = [placement.sequence for placement in placements]
    if sequences != list(range(len(sequences))):
        raise GeometryError(f"checkpoint sequences are not contiguous: {sequences}")

    distances = [placement.distance_from_origin_miles for placement in placements]
    if any(b <= a for a, b in zip(distances, distances[1:])):
        raise GeometryError(f"checkpoint distances are not strictly increasing: {distances}")

    if any(distance > route_miles for distance in distances):
        raise GeometryError("a checkpoint exceeds the route distance")

    if distances[0] != Decimal("0").quantize(MILE_QUANTUM) and placements[0].is_origin:
        raise GeometryError("the origin checkpoint must sit at mile 0")

    if not placements[-1].is_destination or distances[-1] != quantize_miles(route_miles):
        raise GeometryError("the final checkpoint must be the destination at the route distance")

    interval_points = [p for p in placements if p.kind == KIND_INTERVAL]
    if len(interval_points) > 1:
        gaps = [
            later.distance_from_origin_miles - earlier.distance_from_origin_miles
            for earlier, later in zip(interval_points, interval_points[1:])
        ]
        if any(gap != Decimal(interval_miles).quantize(MILE_QUANTUM) for gap in gaps):
            raise GeometryError(f"interval checkpoints are not evenly spaced: {gaps}")


def build_checkpoints(
    geometry: object,
    route_miles: object,
    interval_miles: object,
    include_origin: bool = True,
) -> tuple[GeometryProfile, tuple[CheckpointPlacement, ...]]:
    """Measure a geometry and sample it in one call."""
    profile = measure_geometry(geometry)
    return profile, generate_checkpoints(
        profile, route_miles, interval_miles, include_origin=include_origin
    )


def to_checkpoint_scores(
    placements: Iterable[CheckpointPlacement],
    risks: Mapping[int, CheckpointRisk],
) -> list[CheckpointScore]:
    """Adapt placements into the exact input ``score_route`` expects.

    This is glue, not duplicated logic: no classification, threshold, mileage
    accumulation or ranking happens here (docs/07 owns all of it).
    """
    scores: list[CheckpointScore] = []
    for placement in placements:
        try:
            risk = risks[placement.sequence]
        except KeyError:
            raise ValueError(
                f"no checkpoint risk supplied for sequence {placement.sequence}"
            ) from None
        scores.append(
            CheckpointScore(
                sequence=placement.sequence,
                distance_from_origin_miles=placement.distance_from_origin_miles,
                risk=risk,
                owns_segment=placement.owns_segment,
            )
        )
    return scores


def checkpoints_without_risk(
    placements: Iterable[CheckpointPlacement],
) -> list[CheckpointScore]:
    """Placeholders used by tests and by pre-weather previews.

    Every checkpoint is treated as *unknown* risk, never as low risk: a route
    that has not been sampled yet must not look safe.
    """
    from risk_engine.services import evaluate_checkpoint

    return to_checkpoint_scores(
        placements,
        {
            placement.sequence: evaluate_checkpoint(None, None, None)
            for placement in placements
        },
    )
