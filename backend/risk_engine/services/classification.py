"""
Pure weather classification and combined checkpoint risk.

Functions here accept ordinary Python values (``Decimal`` preferred; ``int``,
``str`` and ``float`` are normalized) and return plain dataclasses. There is no
database, model, settings or network access, which is what makes the boundary
tests in ``risk_engine/tests`` fast and exhaustive (docs/09 9.1).

Rules implemented verbatim from docs/07:
    * 7.1 / 7.2 - wind, rain and snow thresholds with half-open boundaries.
    * 7.3       - load-dependent wind rules, applied to wind only.
    * 7.4       - combined risk is the highest severity, and *any* missing
                  required condition makes the combined result ``unknown``
                  while the known per-condition classifications are preserved.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .thresholds import (
    HEAVY_LOAD_LB,
    RAIN_BANDS,
    REASON_INVALID,
    REASON_MISSING,
    REASON_NEGATIVE,
    REASON_NOT_A_NUMBER,
    SNOW_BANDS,
    VERY_HEAVY_LOAD_LB,
    WIND_BANDS,
    RiskLevel,
    matching_band,
    severity_rank,
)

# Reason codes for the load rules that actually changed a classification.
# Stable identifiers so the UI can explain the adjustment (docs/08 8.5).
LOAD_RULE_NO_TRAVEL = "wind_45_54_mph_load_over_30000_lb_no_travel"
LOAD_RULE_SEVERE = "wind_35_44_mph_load_over_40000_lb_severe"

#: Human-readable explanations keyed by the codes above.
LOAD_RULE_LABELS: dict[str, str] = {
    LOAD_RULE_NO_TRAVEL: (
        "Wind 45-54 mph with a load above 30,000 lb is treated as No Travel."
    ),
    LOAD_RULE_SEVERE: (
        "Wind 35-44 mph with a load above 40,000 lb is treated as Severe."
    ),
}

#: Wind bands where a load rule could change the classification. Outside these
#: bands a missing load has no effect, so no warning is needed.
LOAD_SENSITIVE_LEVELS: frozenset[RiskLevel] = frozenset(
    {RiskLevel.HIGH, RiskLevel.SEVERE}
)

#: Surfaced when ``classify_wind_speed`` is called without a usable load, so the
#: caller can see that the docs/07 7.3 rules were *not* applied. A valid trip
#: always carries a positive load weight; this exists for independent use.
WARNING_LOAD_UNAVAILABLE = (
    "Load weight unavailable, so the load-dependent wind rules "
    "(>30,000 lb and >40,000 lb) could not be applied."
)


def normalize_measurement(raw: object) -> tuple[Decimal | None, str]:
    """Convert a provider value into a ``Decimal`` usable for comparison.

    Returns ``(value, reason)``. ``value`` is ``None`` whenever the input is
    missing or unusable, and ``reason`` explains why (docs/06 6.4: preserve
    nulls; never turn them into zero).
    """
    if raw is None:
        return None, REASON_MISSING

    # bool is an int subclass; True must not become a wind speed of 1.
    if isinstance(raw, bool):
        return None, REASON_INVALID

    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, int):
        value = Decimal(raw)
    elif isinstance(raw, float):
        # Provider adapters should hand over Decimals. Converting through
        # ``str`` keeps this boundary exact instead of inheriting binary
        # float representation error (docs/04 4.4).
        value = Decimal(str(raw))
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None, REASON_MISSING
        try:
            value = Decimal(text)
        except InvalidOperation:
            return None, REASON_INVALID
    else:
        return None, REASON_INVALID

    if value.is_nan() or value.is_infinite():
        return None, REASON_NOT_A_NUMBER
    if value < 0:
        return None, REASON_NEGATIVE
    return value, ""


@dataclass(frozen=True)
class Classification:
    """A single weather condition evaluated against its thresholds."""

    condition: str
    value: Decimal | None
    level: RiskLevel
    reason: str = ""

    @property
    def is_known(self) -> bool:
        return self.level is not RiskLevel.UNKNOWN


@dataclass(frozen=True)
class WindClassification:
    """Wind plus the load-dependent adjustment that produced ``level``."""

    value: Decimal | None
    level: RiskLevel
    base_level: RiskLevel
    load_weight_lb: Decimal | None = None
    load_rule_applied: str = ""
    reason: str = ""
    #: Why the load could not be used ("" when it was valid).
    load_reason: str = ""
    condition: str = "wind"

    @property
    def is_known(self) -> bool:
        return self.level is not RiskLevel.UNKNOWN

    @property
    def load_rule_label(self) -> str:
        return LOAD_RULE_LABELS.get(self.load_rule_applied, "")

    @property
    def load_rules_applicable(self) -> bool:
        """True when the base band is one that a load rule could modify."""
        return self.base_level in LOAD_SENSITIVE_LEVELS

    @property
    def warning(self) -> str:
        """Non-empty when a load-sensitive band was evaluated without a load."""
        if self.load_reason and self.load_rules_applicable:
            return WARNING_LOAD_UNAVAILABLE
        return ""


def _classify_against_bands(
    condition: str,
    raw: object,
    bands: tuple,
) -> tuple[Decimal | None, RiskLevel, str]:
    value, reason = normalize_measurement(raw)
    if value is None:
        return None, RiskLevel.UNKNOWN, reason
    band = matching_band(value, bands)
    if band is None:  # pragma: no cover - the bands cover every non-negative value
        return value, RiskLevel.UNKNOWN, REASON_INVALID
    return value, band.level, ""


def classify_wind_speed(
    wind_mph: object,
    load_weight_lb: object = None,
) -> WindClassification:
    """Classify wind speed, then apply the documented load rules.

    The load rules only ever *increase* wind risk and are never applied to rain
    or snow (docs/07 7.3). Comparisons use strict ``>``: exactly 30,000 lb does
    not trigger the ``>30,000`` rule and exactly 40,000 lb does not trigger the
    ``>40,000`` rule.
    """
    value, level, reason = _classify_against_bands("wind", wind_mph, WIND_BANDS)
    load, load_reason = normalize_measurement(load_weight_lb)

    if value is None:
        return WindClassification(
            value=None,
            level=RiskLevel.UNKNOWN,
            base_level=RiskLevel.UNKNOWN,
            load_weight_lb=load,
            reason=reason,
            load_reason=load_reason,
        )

    adjusted = level
    rule = ""
    if load is not None:
        if level is RiskLevel.SEVERE and load > HEAVY_LOAD_LB:
            adjusted = RiskLevel.NO_TRAVEL
            rule = LOAD_RULE_NO_TRAVEL
        elif level is RiskLevel.HIGH and load > VERY_HEAVY_LOAD_LB:
            adjusted = RiskLevel.SEVERE
            rule = LOAD_RULE_SEVERE
    # Wind >= 55 mph is already No Travel from the bands, which satisfies
    # "No Travel for any load" without a separate branch.

    return WindClassification(
        value=value,
        level=adjusted,
        base_level=level,
        load_weight_lb=load,
        load_rule_applied=rule,
        reason=reason if adjusted is RiskLevel.UNKNOWN else "",
        load_reason=load_reason,
    )


def classify_rain_rate(rain_inches_per_hour: object) -> Classification:
    """Classify rain rate in inches/hour (docs/07 7.1-7.2)."""
    value, level, reason = _classify_against_bands("rain", rain_inches_per_hour, RAIN_BANDS)
    return Classification("rain", value, level, reason)


def classify_snow_rate(snow_inches_per_hour: object) -> Classification:
    """Classify snowfall rate in inches/hour (docs/07 7.1-7.2)."""
    value, level, reason = _classify_against_bands("snow", snow_inches_per_hour, SNOW_BANDS)
    return Classification("snow", value, level, reason)


@dataclass(frozen=True)
class CombinedRisk:
    """Combined checkpoint risk plus the reason it may be incomplete."""

    level: RiskLevel
    unknown_conditions: tuple[str, ...] = ()
    conditions: tuple[Classification | WindClassification, ...] = ()

    @property
    def is_complete(self) -> bool:
        """True only when every required condition was evaluated."""
        return not self.unknown_conditions

    @property
    def is_partial(self) -> bool:
        """Some conditions are known and at least one is missing."""
        return 0 < len(self.unknown_conditions) < len(self.conditions)

    @property
    def has_no_travel(self) -> bool:
        """True when a *known* condition reached No Travel.

        Tracked separately from ``level`` because a checkpoint can carry a
        known No Travel reading while another condition is missing, which makes
        ``level`` unknown (docs/07 7.4) yet must still restrict the route
        (docs/10 10.4).
        """
        return any(
            condition.level is RiskLevel.NO_TRAVEL for condition in self.conditions
        )


def combined_risk(
    *conditions: Classification | WindClassification,
) -> CombinedRisk:
    """Combine per-condition classifications into one checkpoint risk.

    Documented rule (docs/07 7.4): classifying each condition independently and
    taking the highest severity. Amended behaviour: if any required condition is
    missing, the combined level is ``unknown`` and the known classifications are
    preserved rather than discarded.
    """
    if not conditions:
        return CombinedRisk(level=RiskLevel.UNKNOWN, unknown_conditions=())

    unknown = tuple(c.condition for c in conditions if c.level is RiskLevel.UNKNOWN)
    if unknown:
        return CombinedRisk(
            level=RiskLevel.UNKNOWN,
            unknown_conditions=unknown,
            conditions=tuple(conditions),
        )

    highest = max(conditions, key=lambda c: severity_rank(c.level) or 0)
    return CombinedRisk(
        level=highest.level,
        unknown_conditions=(),
        conditions=tuple(conditions),
    )


@dataclass(frozen=True)
class CheckpointRisk:
    """Everything the API needs to report one checkpoint."""

    wind: WindClassification
    rain: Classification
    snow: Classification
    combined: CombinedRisk

    @property
    def conditions(self) -> tuple[WindClassification, Classification, Classification]:
        return (self.wind, self.rain, self.snow)

    @property
    def combined_level(self) -> RiskLevel:
        return self.combined.level

    @property
    def has_no_travel(self) -> bool:
        return self.combined.has_no_travel

    @property
    def unknown_conditions(self) -> tuple[str, ...]:
        return self.combined.unknown_conditions

    @property
    def weather_status(self) -> str:
        """``complete`` / ``partial`` / ``unavailable`` for storage and API.

        Mirrors ``routing.enums.WeatherStatus`` values without importing Django.
        """
        known = sum(1 for condition in self.conditions if condition.is_known)
        if known == len(self.conditions):
            return "complete"
        if known == 0:
            return "unavailable"
        return "partial"

    @property
    def is_weather_complete(self) -> bool:
        return self.weather_status == "complete"

    @property
    def warnings(self) -> tuple[str, ...]:
        """Non-fatal caveats the API should surface alongside the risk.

        Missing weather values are reported through ``unknown_conditions``;
        this carries the separate case of a usable reading whose load-dependent
        rule could not be evaluated.
        """
        warning = self.wind.warning
        return (warning,) if warning else ()


def evaluate_checkpoint(
    wind_mph: object,
    rain_inches_per_hour: object,
    snow_inches_per_hour: object,
    load_weight_lb: object = None,
) -> CheckpointRisk:
    """Classify one checkpoint end to end.

    This is the single entry point the trip orchestration uses, so the ordering
    (classify -> apply load rules -> combine) cannot be bypassed.
    """
    wind = classify_wind_speed(wind_mph, load_weight_lb)
    rain = classify_rain_rate(rain_inches_per_hour)
    snow = classify_snow_rate(snow_inches_per_hour)
    return CheckpointRisk(
        wind=wind,
        rain=rain,
        snow=snow,
        combined=combined_risk(wind, rain, snow),
    )
