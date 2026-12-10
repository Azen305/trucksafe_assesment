"""Shared builders that keep the risk-engine tests about weather and numbers
rather than object plumbing. All helpers return plain Python objects."""

from __future__ import annotations

from decimal import Decimal

from risk_engine.services import (
    CheckpointScore,
    RouteRiskMetrics,
    evaluate_checkpoint,
)


def D(value: object) -> Decimal:
    """Decimal without float contamination."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def risk_for(
    wind: object = None,
    rain: object = None,
    snow: object = None,
    load: object = None,
):
    """Classify a checkpoint from raw weather values."""
    return evaluate_checkpoint(wind, rain, snow, load)


def sample(
    sequence: int,
    distance: object,
    wind: object = None,
    rain: object = None,
    snow: object = None,
    load: object = None,
    owns_segment: bool = True,
) -> CheckpointScore:
    """One scored checkpoint at ``distance`` miles from the route start."""
    return CheckpointScore(
        sequence=sequence,
        distance_from_origin_miles=D(distance),
        risk=risk_for(wind, rain, snow, load),
        owns_segment=owns_segment,
    )


def build_metrics(
    *,
    distance: object = 100,
    low: object = 0,
    moderate: object = 0,
    high: object = 0,
    severe: object = 0,
    no_travel: object = 0,
    unknown: object = 0,
    average: object | None = None,
    contains_no_travel: bool | None = None,
    complete: bool | None = None,
) -> RouteRiskMetrics:
    """A route metric with explicit numbers, for ranking-focused tests."""
    low, moderate, high = D(low), D(moderate), D(high)
    severe, no_travel, unknown = D(severe), D(no_travel), D(unknown)
    scored = low + moderate + high + severe
    return RouteRiskMetrics(
        route_distance_miles=D(distance),
        segments=(),
        low_miles=low,
        moderate_miles=moderate,
        high_miles=high,
        severe_miles=severe,
        no_travel_miles=no_travel,
        unknown_miles=unknown,
        scored_miles=scored,
        average_risk_score=None if average is None else D(average),
        contains_no_travel=(
            no_travel > 0 if contains_no_travel is None else contains_no_travel
        ),
        weather_data_complete=(
            unknown == 0 if complete is None else complete
        ),
    )
