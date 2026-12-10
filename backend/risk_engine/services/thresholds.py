"""
Risk vocabulary, weather thresholds and the boundary convention.

This module is deliberately free of Django models, settings, HTTP clients and
provider code so classification and ranking can be exercised with ordinary
Python objects (docs/07, docs/10 10.5).

Every threshold is a ``Decimal``. Binary floats cannot represent values such as
``0.10`` or ``0.25`` exactly, and the documented boundary ownership rule must
be deterministic (docs/04 4.4: "do not use binary floating-point equality for
boundary classification").

Boundary convention implemented exactly as documented in docs/07 7.2, where
each shared endpoint belongs to the higher category:

    Wind (mph):    <25        [25,35)   [35,45)   [45,55)   >=55
    Rain (in/hr):  <0.10      [0.10,0.25)  [0.25,0.50)  [0.50,1.00]  >1.00
    Snow (in/hr):  <0.5       [0.5,1.0)    [1.0,2.0)    [2.0,3.0]    >3.0

Note the closed upper end of the Severe rain/snow bands: the brief writes
"0.50-1.00 in/hr" as Severe and "> 1.00 in/hr" as No Travel, so exactly 1.00
and exactly 3.0 are Severe.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class RiskLevel(StrEnum):
    """Risk classifications used for wind, rain, snow and combined risk.

    ``UNKNOWN`` is a first-class state: it is never collapsed into ``LOW``
    (docs/10 10.4).
    """

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    SEVERE = "severe"
    NO_TRAVEL = "no_travel"
    UNKNOWN = "unknown"


#: Higher number means more dangerous. ``UNKNOWN`` is intentionally absent:
#: it has no severity and must be handled explicitly by callers.
SEVERITY_RANK: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MODERATE: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.SEVERE: 3,
    RiskLevel.NO_TRAVEL: 4,
}

#: Numeric scale used for the distance-weighted average risk
#: (docs/07 7.5). ``NO_TRAVEL`` is a route restriction rather than a score and
#: ``UNKNOWN`` has no numeric value, so neither appears here.
RISK_SCORE: dict[RiskLevel, Decimal] = {
    RiskLevel.LOW: Decimal("0"),
    RiskLevel.MODERATE: Decimal("1"),
    RiskLevel.HIGH: Decimal("2"),
    RiskLevel.SEVERE: Decimal("3"),
}


def severity_rank(level: RiskLevel) -> int | None:
    """Return the comparable severity of ``level``, or ``None`` if unknown."""
    return SEVERITY_RANK.get(level)


@dataclass(frozen=True)
class Band:
    """One half-open or closed threshold interval.

    ``lower`` is inclusive unless ``lower_closed`` is False, ``upper`` is
    exclusive unless ``upper_closed`` is True. ``None`` means unbounded.
    """

    level: RiskLevel
    lower: Decimal | None = None
    upper: Decimal | None = None
    lower_closed: bool = True
    upper_closed: bool = False

    def contains(self, value: Decimal) -> bool:
        if self.lower is not None:
            if value < self.lower:
                return False
            if value == self.lower and not self.lower_closed:
                return False
        if self.upper is not None:
            if value > self.upper:
                return False
            if value == self.upper and not self.upper_closed:
                return False
        return True


# --- Wind speed (mph) -------------------------------------------------------
WIND_BANDS: tuple[Band, ...] = (
    Band(RiskLevel.LOW, upper=Decimal("25")),
    Band(RiskLevel.MODERATE, lower=Decimal("25"), upper=Decimal("35")),
    Band(RiskLevel.HIGH, lower=Decimal("35"), upper=Decimal("45")),
    Band(RiskLevel.SEVERE, lower=Decimal("45"), upper=Decimal("55")),
    Band(RiskLevel.NO_TRAVEL, lower=Decimal("55")),
)

# --- Rain rate (inches per hour) -------------------------------------------
RAIN_BANDS: tuple[Band, ...] = (
    Band(RiskLevel.LOW, upper=Decimal("0.10")),
    Band(RiskLevel.MODERATE, lower=Decimal("0.10"), upper=Decimal("0.25")),
    Band(RiskLevel.HIGH, lower=Decimal("0.25"), upper=Decimal("0.50")),
    Band(RiskLevel.SEVERE, lower=Decimal("0.50"), upper=Decimal("1.00"), upper_closed=True),
    Band(RiskLevel.NO_TRAVEL, lower=Decimal("1.00"), lower_closed=False),
)

# --- Snow rate (inches per hour) -------------------------------------------
SNOW_BANDS: tuple[Band, ...] = (
    Band(RiskLevel.LOW, upper=Decimal("0.5")),
    Band(RiskLevel.MODERATE, lower=Decimal("0.5"), upper=Decimal("1.0")),
    Band(RiskLevel.HIGH, lower=Decimal("1.0"), upper=Decimal("2.0")),
    Band(RiskLevel.SEVERE, lower=Decimal("2.0"), upper=Decimal("3.0"), upper_closed=True),
    Band(RiskLevel.NO_TRAVEL, lower=Decimal("3.0"), lower_closed=False),
)

# --- Load-dependent wind rules (docs/07 7.3) --------------------------------
#: Wind at or above this value is No Travel for any load. Kept as a named
#: constant for documentation; the wind bands already express it.
NO_TRAVEL_WIND_MPH = Decimal("55")

#: Wind in [45, 55) mph combined with a load strictly above this weight
#: becomes No Travel.
HEAVY_LOAD_LB = Decimal("30000")

#: Wind in [35, 45) mph combined with a load strictly above this weight
#: becomes Severe.
VERY_HEAVY_LOAD_LB = Decimal("40000")

# --- Invalid-input reasons ---------------------------------------------------
#: ``Classification.reason`` values. They keep "why is this unknown" visible
#: instead of silently degrading a checkpoint to low risk.
REASON_MISSING = "missing"
REASON_NEGATIVE = "negative"
REASON_NOT_A_NUMBER = "not_a_number"
REASON_INVALID = "invalid"


def matching_band(value: Decimal, bands: tuple[Band, ...]) -> Band | None:
    """Return the single band containing ``value``.

    Raises ``ValueError`` when the table is misconfigured so an overlap can
    never silently pick an arbitrary category.
    """
    matches = [band for band in bands if band.contains(value)]
    if len(matches) > 1:
        raise ValueError(
            f"Threshold bands overlap for value {value}: {[b.level for b in matches]}"
        )
    return matches[0] if matches else None
