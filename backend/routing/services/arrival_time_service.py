"""
Estimated checkpoint arrival times (docs/06 6.3, docs/02 2.6).

Two documented methods are supported:

``provider_segments``
    Cumulative duration milestones supplied by the routing provider. Preferred
    because it reflects the route's real travel-time profile (city traffic,
    motorway, ferries) instead of assuming a constant speed.

``distance_interpolation``
    Fallback: ``total_duration * (cumulative_distance / route_distance)``. This
    assumes an even spread of speed along the route and is always labelled an
    estimate.

Invariants guaranteed for both methods, and tested:

* the origin sample arrives exactly at the departure instant,
* the destination arrives exactly at ``departure + total_duration``,
* arrival times are strictly increasing along the route,
* every timestamp is timezone-aware and normalised to UTC,
* every estimate records the method that produced it.

A provider profile that cannot be trusted (non-monotonic, not covering the
whole route, inconsistent total duration) is *rejected and replaced* by the
fallback, with the reason recorded, rather than being partially used.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Sequence

#: Values match ``routing.enums.ArrivalTimeMethod``; kept as plain strings so
#: this module does not import Django.
METHOD_PROVIDER_SEGMENTS = "provider_segments"
METHOD_DISTANCE_INTERPOLATION = "distance_interpolation"

#: The provider profile is accepted when its final milestone lands within this
#: many miles of the reported route distance.
DISTANCE_COVERAGE_TOLERANCE_MILES = Decimal("0.01")

#: Whole seconds are all the resolution a forecast lookup needs.
DURATION_TOLERANCE_SECONDS = 1


class ArrivalTimeError(ValueError):
    """Raised when an ETA cannot be derived honestly."""


@dataclass(frozen=True)
class SegmentTiming:
    """A provider-provided cumulative duration milestone."""

    end_distance_miles: Decimal
    cumulative_seconds: int

    @classmethod
    def parse(cls, raw: object) -> "SegmentTiming":
        if isinstance(raw, SegmentTiming):
            return raw
        if isinstance(raw, dict):
            try:
                distance = raw["end_distance_miles"]
                seconds = raw["cumulative_seconds"]
            except KeyError:
                raise ArrivalTimeError(
                    "provider segment timing needs 'end_distance_miles' and "
                    "'cumulative_seconds'"
                ) from None
        else:
            try:
                distance, seconds = tuple(raw)
            except (TypeError, ValueError):
                raise ArrivalTimeError(
                    f"provider segment timing is not a pair: {raw!r}"
                ) from None
        try:
            distance = distance if isinstance(distance, Decimal) else Decimal(str(distance))
            seconds = int(seconds)
        except (TypeError, ValueError, ArithmeticError):
            raise ArrivalTimeError(f"provider segment timing is malformed: {raw!r}") from None
        # NaN and infinity compare False against everything, which would let a
        # corrupt milestone slip through the monotonicity checks below.
        if not distance.is_finite() or distance < 0:
            raise ArrivalTimeError(
                f"provider segment distance must be finite and non-negative: {distance!r}"
            )
        if seconds < 0:
            raise ArrivalTimeError(
                f"provider segment duration cannot be negative: {seconds}"
            )
        return cls(end_distance_miles=distance, cumulative_seconds=seconds)


@dataclass(frozen=True)
class ArrivalEstimate:
    """One checkpoint's estimated arrival, ready for persistence."""

    sequence: int
    kind: str
    distance_from_origin_miles: Decimal
    elapsed_seconds: int
    estimated_arrival_at: datetime
    method: str
    #: Always True: docs/06 6.3 requires ETAs to be marked as estimates.
    is_estimate: bool = True
    note: str = ""


@dataclass(frozen=True)
class ArrivalTiming:
    """The full ETA pass for one route."""

    method: str
    estimates: tuple[ArrivalEstimate, ...]
    fallback_reason: str = ""

    @property
    def by_sequence(self) -> dict[int, ArrivalEstimate]:
        return {estimate.sequence: estimate for estimate in self.estimates}

    @property
    def destination(self) -> ArrivalEstimate:
        return self.estimates[-1]

    @property
    def total_elapsed_seconds(self) -> int:
        return self.estimates[-1].elapsed_seconds


def normalize_departure(departure_at: object) -> datetime:
    """Require an aware timestamp and convert it to UTC (docs/02 2.6)."""
    if not isinstance(departure_at, datetime):
        raise ArrivalTimeError(
            f"departure time must be a datetime, got {type(departure_at).__name__}"
        )
    if departure_at.tzinfo is None or departure_at.tzinfo.utcoffset(departure_at) is None:
        raise ArrivalTimeError(
            "departure time must be timezone-aware; the backend must not assume "
            "a timezone for the user's input"
        )
    return departure_at.astimezone(timezone.utc)


def _whole_seconds(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _positive_miles(route_miles: object) -> Decimal:
    if route_miles is None or isinstance(route_miles, bool):
        raise ArrivalTimeError("route distance must be a positive number")
    try:
        total = route_miles if isinstance(route_miles, Decimal) else Decimal(str(route_miles))
    except Exception:
        raise ArrivalTimeError(f"route distance is not a number: {route_miles!r}") from None
    if total <= 0:
        raise ArrivalTimeError(f"route distance must be greater than zero, got {total}")
    return total


def _positive_duration(total_duration_seconds: object) -> int:
    if total_duration_seconds is None or isinstance(total_duration_seconds, bool):
        raise ArrivalTimeError("route duration must be a positive number of seconds")
    try:
        duration = int(total_duration_seconds)
    except (TypeError, ValueError):
        raise ArrivalTimeError(
            f"route duration is not a whole number of seconds: {total_duration_seconds!r}"
        ) from None
    if duration <= 0:
        raise ArrivalTimeError(f"route duration must be greater than zero, got {duration}")
    return duration


def _usable_timings(
    segment_timings: Sequence[SegmentTiming] | Iterable[object] | None,
    route_miles: Decimal,
    total_duration_seconds: int,
) -> tuple[tuple[SegmentTiming, ...] | None, str]:
    """Validate a provider profile, returning ``(profile, rejection_reason)``."""
    if not segment_timings:
        return None, "the provider supplied no segment durations"

    try:
        timings = tuple(SegmentTiming.parse(item) for item in segment_timings)
    except ArrivalTimeError as error:
        return None, str(error)

    if len(timings) < 2:
        return None, "a provider profile needs at least two timing milestones"

    previous_distance = Decimal("0")
    previous_seconds = 0
    for index, timing in enumerate(timings):
        if timing.end_distance_miles <= previous_distance:
            return None, (
                f"provider segment distances are not increasing at milestone "
                f"{index + 1} ({timing.end_distance_miles} after {previous_distance})"
            )
        if timing.cumulative_seconds <= previous_seconds:
            return None, (
                f"provider segment durations are not increasing at milestone "
                f"{index + 1} ({timing.cumulative_seconds}s after {previous_seconds}s)"
            )
        previous_distance = timing.end_distance_miles
        previous_seconds = timing.cumulative_seconds

    shortfall = route_miles - previous_distance
    if shortfall > DISTANCE_COVERAGE_TOLERANCE_MILES:
        return None, (
            f"provider segment durations stop {shortfall} miles short of the "
            f"route end ({previous_distance} of {route_miles} miles)"
        )

    mismatch = abs(previous_seconds - total_duration_seconds)
    if mismatch > DURATION_TOLERANCE_SECONDS:
        return None, (
            f"provider segment durations total {previous_seconds}s but the route "
            f"duration is {total_duration_seconds}s"
        )

    # Snap the profile onto the authoritative route end so the destination lands
    # exactly on departure + total duration.
    return (
        tuple(timings[:-1]) + (
            SegmentTiming(
                end_distance_miles=route_miles,
                cumulative_seconds=total_duration_seconds,
            ),
        ),
        "",
    )


def _elapsed_at(distance: Decimal, route_miles: Decimal, total_seconds: int) -> int:
    """Fallback method: even spread of duration over distance."""
    if distance <= 0:
        return 0
    if distance >= route_miles:
        return total_seconds
    return _whole_seconds(Decimal(total_seconds) * distance / route_miles)


def _elapsed_from_profile(
    distance: Decimal,
    timings: Sequence[SegmentTiming],
    total_seconds: int,
) -> int:
    """Preferred method: piecewise-linear over the provider's milestones."""
    if distance <= 0:
        return 0
    previous_distance = Decimal("0")
    previous_seconds = 0
    for timing in timings:
        if distance <= timing.end_distance_miles:
            span = timing.end_distance_miles - previous_distance
            if span <= 0:
                return timing.cumulative_seconds
            fraction = (distance - previous_distance) / span
            elapsed = previous_seconds + _whole_seconds(
                Decimal(timing.cumulative_seconds - previous_seconds) * fraction
            )
            return min(elapsed, total_seconds)
        previous_distance = timing.end_distance_miles
        previous_seconds = timing.cumulative_seconds
    return total_seconds


def _enforce_monotonic(
    elapseds: Sequence[int],
    distances: Sequence[Decimal],
    total_seconds: int,
) -> tuple[list[int], set[int], str]:
    """Guarantee strict increase, nudging rounded ties by one second.

    Returns the adjusted elapsed times, the indexes that were actually nudged
    (so only those checkpoints carry the note) and the explanation itself.
    """
    adjusted = list(elapseds)
    if distances[0] <= 0:
        adjusted[0] = 0
    note = ""
    nudged: set[int] = set()
    for index in range(1, len(adjusted) - 1):
        if adjusted[index] <= adjusted[index - 1]:
            ceiling = total_seconds - 1
            if adjusted[index - 1] >= ceiling:
                raise ArrivalTimeError(
                    "route duration is too short to place every checkpoint at a "
                    "distinct arrival time"
                )
            adjusted[index] = min(adjusted[index - 1] + 1, ceiling)
            nudged.add(index)
            note = (
                "Two checkpoints rounded to the same second; the later one was "
                "nudged forward by one second to keep arrival times increasing."
            )
    adjusted[-1] = total_seconds
    if len(adjusted) > 1 and adjusted[-2] >= adjusted[-1]:
        raise ArrivalTimeError(
            "the final interior checkpoint does not arrive before the destination"
        )
    return adjusted, nudged, note


def estimate_arrival_times(
    departure_at: object,
    route_miles: object,
    total_duration_seconds: object,
    checkpoints: Sequence[object],
    segment_timings: Sequence[SegmentTiming] | Iterable[object] | None = None,
) -> ArrivalTiming:
    """Compute an aware arrival timestamp for every placed checkpoint.

    ``checkpoints`` are ``CheckpointPlacement`` objects (or anything exposing
    ``sequence``, ``kind`` and ``distance_from_origin_miles``).
    """
    departure = normalize_departure(departure_at)
    total_miles = _positive_miles(route_miles)
    total_seconds = _positive_duration(total_duration_seconds)

    if not checkpoints:
        raise ArrivalTimeError("no checkpoints were supplied for arrival estimation")

    distances: list[Decimal] = []
    for placement in checkpoints:
        distance = getattr(placement, "distance_from_origin_miles", None)
        if distance is None:
            raise ArrivalTimeError("every checkpoint needs a distance_from_origin_miles")
        try:
            value = distance if isinstance(distance, Decimal) else Decimal(str(distance))
        except Exception:
            raise ArrivalTimeError(
                f"checkpoint distance is not a number: {distance!r}"
            ) from None
        if value < 0:
            raise ArrivalTimeError(f"checkpoint distance cannot be negative: {value}")
        distances.append(value)

    if any(later <= earlier for earlier, later in zip(distances, distances[1:])):
        raise ArrivalTimeError("checkpoint distances must be strictly increasing")
    if distances[-1] > total_miles:
        raise ArrivalTimeError(
            f"the last checkpoint sits at {distances[-1]} miles on a {total_miles} mile route"
        )

    profile, reason = _usable_timings(segment_timings, total_miles, total_seconds)
    if profile is not None:
        method = METHOD_PROVIDER_SEGMENTS
        raw = [
            _elapsed_from_profile(distance, profile, total_seconds) for distance in distances
        ]
        fallback_reason = ""
    else:
        method = METHOD_DISTANCE_INTERPOLATION
        raw = [_elapsed_at(distance, total_miles, total_seconds) for distance in distances]
        fallback_reason = reason

    elapseds, nudged, note = _enforce_monotonic(raw, distances, total_seconds)
    # Both explanations survive: ``fallback_reason`` says why the method was
    # chosen, ``note`` says what had to be adjusted to keep arrivals increasing.

    estimates = tuple(
        ArrivalEstimate(
            sequence=int(placement.sequence),
            kind=str(getattr(placement, "kind", "interval")),
            distance_from_origin_miles=distance,
            elapsed_seconds=elapsed,
            estimated_arrival_at=departure + timedelta(seconds=elapsed),
            method=method,
            is_estimate=True,
            note=note if index in nudged else "",
        )
        for index, (placement, distance, elapsed) in enumerate(
            zip(checkpoints, distances, elapseds)
        )
    )
    return ArrivalTiming(
        method=method,
        estimates=estimates,
        fallback_reason=fallback_reason,
    )


def route_arrival_time(
    departure_at: object,
    total_duration_seconds: object,
) -> datetime:
    """``RouteOption.estimated_arrival_at`` for the whole route."""
    departure = normalize_departure(departure_at)
    return departure + timedelta(seconds=_positive_duration(total_duration_seconds))
