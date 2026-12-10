"""
The TruckSafe risk engine: pure, deterministic and framework-free.

Everything the rest of the backend needs is re-exported here so callers do not
depend on module layout:

    * ``evaluate_checkpoint`` - wind/rain/snow -> per-condition + combined risk
    * ``score_route``         - checkpoints -> Severe/High miles + average risk
    * ``rank_routes``         - routes -> ordering, recommendation and reasons

No module in this package imports Django models, settings, database querysets,
HTTP clients or provider code, so the whole engine runs against ordinary Python
objects in ``SimpleTestCase`` (docs/09 9.1, docs/10 10.5).
"""

from .classification import (
    LOAD_RULE_LABELS,
    LOAD_RULE_NO_TRAVEL,
    LOAD_RULE_SEVERE,
    LOAD_SENSITIVE_LEVELS,
    WARNING_LOAD_UNAVAILABLE,
    CheckpointRisk,
    Classification,
    CombinedRisk,
    WindClassification,
    classify_rain_rate,
    classify_snow_rate,
    classify_wind_speed,
    combined_risk,
    evaluate_checkpoint,
    normalize_measurement,
)
from .recommendation import (
    METRIC_LABELS,
    UNRANKED_AVERAGE,
    RankedRoute,
    RouteCandidate,
    RouteRanking,
    rank_routes,
    sort_key,
)
from .scoring import (
    MILE_EXPONENT,
    SCORE_EXPONENT,
    CheckpointScore,
    RiskSegment,
    RouteRiskMetrics,
    quantize_miles,
    quantize_score,
    score_route,
)
from .thresholds import (
    HEAVY_LOAD_LB,
    NO_TRAVEL_WIND_MPH,
    RAIN_BANDS,
    REASON_INVALID,
    REASON_MISSING,
    REASON_NEGATIVE,
    REASON_NOT_A_NUMBER,
    RISK_SCORE,
    SEVERITY_RANK,
    SNOW_BANDS,
    VERY_HEAVY_LOAD_LB,
    WIND_BANDS,
    Band,
    RiskLevel,
    matching_band,
    severity_rank,
)

__all__ = [
    "HEAVY_LOAD_LB",
    "MILE_EXPONENT",
    "NO_TRAVEL_WIND_MPH",
    "REASON_INVALID",
    "REASON_MISSING",
    "REASON_NEGATIVE",
    "REASON_NOT_A_NUMBER",
    "SCORE_EXPONENT",
    "UNRANKED_AVERAGE",
    "VERY_HEAVY_LOAD_LB",
    "Band",
    "CheckpointRisk",
    "CheckpointScore",
    "Classification",
    "CombinedRisk",
    "LOAD_RULE_LABELS",
    "LOAD_RULE_NO_TRAVEL",
    "LOAD_RULE_SEVERE",
    "LOAD_SENSITIVE_LEVELS",
    "WARNING_LOAD_UNAVAILABLE",
    "METRIC_LABELS",
    "RAIN_BANDS",
    "RISK_SCORE",
    "RankedRoute",
    "RiskLevel",
    "RiskSegment",
    "RouteCandidate",
    "RouteRanking",
    "RouteRiskMetrics",
    "SEVERITY_RANK",
    "SNOW_BANDS",
    "WIND_BANDS",
    "WindClassification",
    "classify_rain_rate",
    "classify_snow_rate",
    "classify_wind_speed",
    "combined_risk",
    "evaluate_checkpoint",
    "matching_band",
    "normalize_measurement",
    "quantize_miles",
    "quantize_score",
    "rank_routes",
    "score_route",
    "severity_rank",
    "sort_key",
]
