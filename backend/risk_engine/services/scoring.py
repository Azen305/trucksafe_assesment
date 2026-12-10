"""
Route-level risk metrics derived from checkpoint risk.

Segment attribution (docs/07 7.6): the risk of checkpoint *i* is assigned to the
route segment running from checkpoint ``i-1`` up to checkpoint ``i``. The origin
sample owns no segment, so a 10-mile interval at the start of a route is covered
by the first interval checkpoint.

Distance weighting (docs/07 7.5): ``average_risk_score`` is weighted by segment
length rather than by checkpoint count, so a short dangerous segment cannot be
diluted by many long safe ones and a long safe segment cannot hide a short
dangerous one.

No segment is counted twice: every route mile ends up in exactly one of the six
category accumulators, which ``test_scoring`` asserts against the route distance.
Any mile not covered by a checkpoint (which only happens when a route is missing
its destination endpoint) is accumulated as Unknown rather than assumed safe.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .classification import CheckpointRisk, normalize_measurement
from .thresholds import RISK_SCORE, RiskLevel

#: Storage/display precision. Metrics are kept exact internally and rounded
#: only at the persistence boundary (docs/02 2.6: round only for display).
MILE_EXPONENT = Decimal("0.001")
SCORE_EXPONENT = Decimal("0.0001")


def quantize_miles(value: Decimal | None, exponent: Decimal = MILE_EXPONENT) -> Decimal | None:
    """Round a mile figure half-up for storage or display."""
    if value is None:
        return None
    return value.quantize(exponent, rounding=ROUND_HALF_UP)


def quantize_score(
    value: Decimal | None,
    exponent: Decimal = SCORE_EXPONENT,
) -> Decimal | None:
    """Round an average risk score half-up, preserving ``None``."""
    if value is None:
        return None
    return value.quantize(exponent, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CheckpointScore:
    """One checkpoint reduced to what scoring needs: distance and risk."""

    sequence: int
    distance_from_origin_miles: Decimal
    risk: CheckpointRisk
    #: Origin samples are informational only and must not own a segment
    #: (docs/06 6.2).
    owns_segment: bool = True


@dataclass(frozen=True)
class RiskSegment:
    """A contiguous stretch of route covered by one checkpoint's risk."""

    sequence: int
    start_distance_miles: Decimal
    end_distance_miles: Decimal
    length_miles: Decimal
    level: RiskLevel
    has_no_travel: bool
    scored: bool

    @property
    def score(self) -> Decimal | None:
        return RISK_SCORE.get(self.level)


@dataclass(frozen=True)
class RouteRiskMetrics:
    """Everything docs/07 7.8 requires a route to expose."""

    route_distance_miles: Decimal
    segments: tuple[RiskSegment, ...]
    low_miles: Decimal
    moderate_miles: Decimal
    high_miles: Decimal
    severe_miles: Decimal
    no_travel_miles: Decimal
    unknown_miles: Decimal
    scored_miles: Decimal
    average_risk_score: Decimal | None
    contains_no_travel: bool
    weather_data_complete: bool

    @property
    def attributed_miles(self) -> Decimal:
        """Total miles placed in a category; must equal the route distance."""
        return (
            self.low_miles
            + self.moderate_miles
            + self.high_miles
            + self.severe_miles
            + self.no_travel_miles
            + self.unknown_miles
        )

    @property
    def has_unattributed_miles(self) -> bool:
        return self.attributed_miles != self.route_distance_miles


def _required_distance(value: object, label: str) -> Decimal:
    distance, reason = normalize_measurement(value)
    if distance is None:
        raise ValueError(f"{label} must be a non-negative number (got {reason or value!r})")
    return distance


def _build_segments(
    route_distance_miles: Decimal,
    samples: list[CheckpointScore],
) -> list[RiskSegment]:
    segments: list[RiskSegment] = []
    cursor = Decimal("0")
    last_sample: CheckpointScore | None = None

    for sample in samples:
        end = sample.distance_from_origin_miles
        if end < cursor:
            # Out-of-order or duplicate distances cannot create negative
            # segments; the sample simply owns nothing.
            continue
        if end > route_distance_miles:
            end = route_distance_miles
        length = end - cursor
        if length > 0:
            segments.append(
                RiskSegment(
                    sequence=sample.sequence,
                    start_distance_miles=cursor,
                    end_distance_miles=end,
                    length_miles=length,
                    level=sample.risk.combined_level,
                    has_no_travel=sample.risk.has_no_travel,
                    scored=sample.risk.combined_level in RISK_SCORE,
                )
            )
        cursor = end
        last_sample = sample

    if cursor < route_distance_miles:
        # Mileage beyond the last checkpoint. Stage 3 always emits a destination
        # endpoint, so this only triggers for deliberately incomplete input. The
        # uncovered miles are reported as Unknown rather than inheriting the last
        # checkpoint's level: unevaluated miles must never look safe
        # (docs/10 10.4).
        segments.append(
            RiskSegment(
                sequence=last_sample.sequence if last_sample is not None else 0,
                start_distance_miles=cursor,
                end_distance_miles=route_distance_miles,
                length_miles=route_distance_miles - cursor,
                level=RiskLevel.UNKNOWN,
                has_no_travel=False,
                scored=False,
            )
        )

    return segments


def score_route(
    route_distance_miles: object,
    checkpoints: list[CheckpointScore] | tuple[CheckpointScore, ...],
) -> RouteRiskMetrics:
    """Turn checkpoint risk into Severe/High miles and a weighted average.

    ``route_distance_miles`` must be positive; a zero-length route is a data
    error rather than something to average over.
    """
    total = _required_distance(route_distance_miles, "route_distance_miles")
    if total <= 0:
        raise ValueError("route_distance_miles must be greater than zero")

    samples = [
        sample
        for sample in checkpoints
        if sample.owns_segment and sample.risk is not None
    ]
    samples.sort(key=lambda sample: (sample.distance_from_origin_miles, sample.sequence))

    accumulators: dict[RiskLevel, Decimal] = {
        level: Decimal("0")
        for level in (
            RiskLevel.LOW,
            RiskLevel.MODERATE,
            RiskLevel.HIGH,
            RiskLevel.SEVERE,
            RiskLevel.NO_TRAVEL,
            RiskLevel.UNKNOWN,
        )
    }
    score_numerator = Decimal("0")
    scored_miles = Decimal("0")
    contains_no_travel = False

    segments = _build_segments(total, samples)
    for segment in segments:
        accumulators[segment.level] += segment.length_miles
        contains_no_travel = contains_no_travel or segment.has_no_travel
        score = segment.score
        if segment.scored and score is not None:
            score_numerator += score * segment.length_miles
            scored_miles += segment.length_miles

    average = (
        score_numerator / scored_miles
        if scored_miles > 0
        else None
    )

    attributed = sum(accumulators.values(), Decimal("0"))

    return RouteRiskMetrics(
        route_distance_miles=total,
        segments=tuple(segments),
        low_miles=accumulators[RiskLevel.LOW],
        moderate_miles=accumulators[RiskLevel.MODERATE],
        high_miles=accumulators[RiskLevel.HIGH],
        severe_miles=accumulators[RiskLevel.SEVERE],
        no_travel_miles=accumulators[RiskLevel.NO_TRAVEL],
        unknown_miles=accumulators[RiskLevel.UNKNOWN],
        scored_miles=scored_miles,
        average_risk_score=average,
        contains_no_travel=contains_no_travel,
        # Known No Travel miles are complete data, not missing data; only
        # unevaluated or unaccounted mileage makes a route incomplete.
        weather_data_complete=(
            accumulators[RiskLevel.UNKNOWN] == 0 and attributed == total
        ),
    )
