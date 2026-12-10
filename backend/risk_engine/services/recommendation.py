"""
Deterministic route ranking and recommendation (docs/07 7.7-7.8).

Sorting is lexicographic: a route is only compared on a lower-priority metric
when every higher-priority metric is equal, so a short travel time can never
outweigh extra Severe miles (docs/10 10.4).

Order of comparison:
    1. No Travel present        (routes without it are preferred - docs/07 7.7)
    2. severe_miles             ascending
    3. high_miles               ascending
    4. average_risk_score       ascending
    5. travel time              ascending
    6. weather completeness     (only breaks a full tie above)
    7. provider route order     (final determinism, never overrides 1-5)

A route whose average risk could not be computed is compared as if it were the
worst possible average, so incomplete data can never look safer than evaluated
data (docs/03 3.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .scoring import (
    RouteRiskMetrics,
    quantize_miles,
    quantize_score,
)

#: Sorts above every finite average risk score without being a float.
UNRANKED_AVERAGE = Decimal("Infinity")

METRIC_LABELS: tuple[str, ...] = (
    "No Travel condition",
    "Severe miles",
    "High miles",
    "average risk",
    "travel time",
    "weather completeness",
    "provider route order",
)


@dataclass(frozen=True)
class RouteCandidate:
    """A route plus the data the ranking needs. Ids stay opaque to the engine."""

    route_id: str
    route_index: int
    duration_seconds: int
    metrics: RouteRiskMetrics


@dataclass(frozen=True)
class RankedRoute:
    route_id: str
    route_index: int
    ranking_position: int
    is_recommended: bool
    is_eligible: bool
    reason: str
    duration_seconds: int
    metrics: RouteRiskMetrics


@dataclass(frozen=True)
class RouteRanking:
    ranked_routes: tuple[RankedRoute, ...]
    recommended_route_id: str | None
    no_safe_route_reason: str = ""

    @property
    def positions(self) -> dict[str, int]:
        return {route.route_id: route.ranking_position for route in self.ranked_routes}

    @property
    def recommended(self) -> RankedRoute | None:
        for route in self.ranked_routes:
            if route.is_recommended:
                return route
        return None


def sort_key(candidate: RouteCandidate) -> tuple[Decimal, ...]:
    """Build the lexicographic comparison key for one route."""
    metrics = candidate.metrics
    average = (
        metrics.average_risk_score
        if metrics.average_risk_score is not None
        else UNRANKED_AVERAGE
    )
    return (
        Decimal("1") if metrics.contains_no_travel else Decimal("0"),
        metrics.severe_miles,
        metrics.high_miles,
        average,
        Decimal(candidate.duration_seconds),
        Decimal("0") if metrics.weather_data_complete else Decimal("1"),
        Decimal(candidate.route_index),
    )


def _miles(value: Decimal) -> str:
    quantized = quantize_miles(value) or Decimal("0")
    return f"{quantized} mi"


def _duration_text(seconds: int) -> str:
    hours, remainder = divmod(int(seconds), 3600)
    minutes = remainder // 60
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


def _average_text(metrics: RouteRiskMetrics) -> str:
    if metrics.average_risk_score is None:
        return "unavailable"
    return str(quantize_score(metrics.average_risk_score))


def _metric_value(candidate: RouteCandidate, index: int) -> str:
    metrics = candidate.metrics
    if index == 0:
        return "present" if metrics.contains_no_travel else "none"
    if index == 1:
        return _miles(metrics.severe_miles)
    if index == 2:
        return _miles(metrics.high_miles)
    if index == 3:
        return _average_text(metrics)
    if index == 4:
        return _duration_text(candidate.duration_seconds)
    if index == 5:
        return "complete" if metrics.weather_data_complete else "incomplete"
    return f"route {candidate.route_index}"


def _deciding_comparison(
    candidate: RouteCandidate,
    key: tuple[Decimal, ...],
    previous: RouteCandidate | None,
    previous_key: tuple[Decimal, ...] | None,
) -> str:
    """Explain which metric placed this route below the route above it."""
    if previous is None or previous_key is None:
        return ""

    for index, (mine, theirs) in enumerate(zip(key, previous_key)):
        if mine != theirs:
            return (
                f"Ranked below {previous.route_id}: decided on "
                f"{METRIC_LABELS[index]} ({_metric_value(candidate, index)} vs "
                f"{_metric_value(previous, index)})."
            )

    return (
        f"Ranked after {previous.route_id}; all ranking metrics are equal, so "
        f"provider route order breaks the tie."
    )


def _metrics_summary(candidate: RouteCandidate) -> str:
    metrics = candidate.metrics
    return (
        f"Severe miles {_miles(metrics.severe_miles)}, "
        f"High miles {_miles(metrics.high_miles)}, "
        f"average risk {_average_text(metrics)} over "
        f"{_miles(metrics.scored_miles)} scored miles, "
        f"travel time {_duration_text(candidate.duration_seconds)}, "
        f"No Travel miles {_miles(metrics.no_travel_miles)}, "
        f"unknown miles {_miles(metrics.unknown_miles)}."
    )


def _caveats(candidate: RouteCandidate) -> list[str]:
    metrics = candidate.metrics
    notes: list[str] = []
    if metrics.contains_no_travel:
        notes.append(
            "Not eligible for recommendation: the route contains No Travel "
            "conditions."
        )
    if not metrics.weather_data_complete:
        notes.append(
            "Weather data incomplete, so risk may be understated; the route is "
            "not presented as fully evaluated."
        )
    if metrics.average_risk_score is None:
        notes.append(
            "Average risk could not be calculated and is treated as the worst "
            "case when ranking."
        )
    return notes


def _build_reason(
    candidate: RouteCandidate,
    key: tuple[Decimal, ...],
    position: int,
    total: int,
    previous: RouteCandidate | None,
    previous_key: tuple[Decimal, ...] | None,
    is_recommended: bool,
    best_eligible: RouteCandidate | None,
) -> str:
    parts = [f"Ranked {position} of {total}."]

    if is_recommended:
        parts.append(
            "Recommended as the safest available route by the documented "
            "priority order."
        )
    elif not candidate.metrics.contains_no_travel and best_eligible is not None:
        parts.append(
            "Not recommended: ranks below the recommended route "
            f"{best_eligible.route_id}."
        )

    comparison = _deciding_comparison(candidate, key, previous, previous_key)
    if comparison:
        parts.append(comparison)

    parts.append(_metrics_summary(candidate))
    parts.extend(_caveats(candidate))
    return " ".join(parts)


def rank_routes(
    candidates: list[RouteCandidate] | tuple[RouteCandidate, ...],
) -> RouteRanking:
    """Rank route alternatives and select the recommended route.

    A route containing any No Travel checkpoint is never recommended, even when
    it would otherwise sort first. When every route contains No Travel the
    result carries no recommendation at all (docs/07 7.7).
    """
    ordered = sorted(candidates, key=sort_key)
    total = len(ordered)

    if not ordered:
        return RouteRanking(
            ranked_routes=(),
            recommended_route_id=None,
            no_safe_route_reason="No route alternatives were available to rank.",
        )

    keys = [sort_key(candidate) for candidate in ordered]
    eligible_positions = [
        index for index, candidate in enumerate(ordered)
        if not candidate.metrics.contains_no_travel
    ]
    recommended_index = eligible_positions[0] if eligible_positions else None
    best_eligible = (
        ordered[recommended_index] if recommended_index is not None else None
    )

    ranked: list[RankedRoute] = []
    for index, candidate in enumerate(ordered):
        previous = ordered[index - 1] if index else None
        previous_key = keys[index - 1] if index else None
        is_recommended = index == recommended_index
        ranked.append(
            RankedRoute(
                route_id=candidate.route_id,
                route_index=candidate.route_index,
                ranking_position=index + 1,
                is_recommended=is_recommended,
                is_eligible=not candidate.metrics.contains_no_travel,
                reason=_build_reason(
                    candidate=candidate,
                    key=keys[index],
                    position=index + 1,
                    total=total,
                    previous=previous,
                    previous_key=previous_key,
                    is_recommended=is_recommended,
                    best_eligible=best_eligible,
                ),
                duration_seconds=candidate.duration_seconds,
                metrics=candidate.metrics,
            )
        )

    no_safe_route_reason = ""
    if recommended_index is None:
        no_safe_route_reason = (
            f"No route is recommended as safe: all {total} route alternatives "
            f"contain No Travel weather conditions."
        )

    return RouteRanking(
        ranked_routes=tuple(ranked),
        recommended_route_id=(
            ordered[recommended_index].route_id if recommended_index is not None else None
        ),
        no_safe_route_reason=no_safe_route_reason,
    )
