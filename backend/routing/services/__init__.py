"""
Routing services: geometry, checkpoint sampling and arrival estimation.

Re-exported so callers (weather sampling in Stage 5, trip orchestration in
Stage 6) do not depend on the internal module split:

    * ``geo``               - haversine measurement and distance interpolation
    * ``checkpoint_service``- interval checkpoints plus the destination endpoint
    * ``arrival_time_service`` - ETA per checkpoint, two documented methods
    * ``route_service``     - normalises a provider route into a PlannedRoute

``geo``, ``checkpoint_service`` and ``arrival_time_service`` are pure Python and
hold no risk logic: classification, scoring and ranking live in
``risk_engine.services`` (docs/07) and are never duplicated here.
"""

from .arrival_time_service import (
    METHOD_DISTANCE_INTERPOLATION,
    METHOD_PROVIDER_SEGMENTS,
    ArrivalEstimate,
    ArrivalTimeError,
    ArrivalTiming,
    SegmentTiming,
    estimate_arrival_times,
    normalize_departure,
    route_arrival_time,
)
from .checkpoint_service import (
    ALLOWED_INTERVAL_MILES,
    DESTINATION_TOLERANCE_MILES,
    KIND_DESTINATION,
    KIND_INTERVAL,
    KIND_ORIGIN,
    CheckpointPlacement,
    build_checkpoints,
    generate_checkpoints,
    interval_distances,
    to_checkpoint_scores,
    validate_interval,
)
from .geo import (
    EARTH_RADIUS_KM,
    EARTH_RADIUS_MILES,
    KM_PER_MILE,
    Coordinate,
    GeometryError,
    GeometryProfile,
    coordinate_at_miles,
    coordinate_sequence,
    fraction_along,
    geojson_linestring,
    haversine_miles,
    measure_geometry,
    quantize_coordinate,
    quantize_miles,
    validate_sequence,
)
from .route_service import (
    GEOMETRY_MISMATCH_WARNING,
    PlannedCheckpoint,
    PlannedRoute,
    ProviderRoute,
    RoutePlanningError,
    plan_route,
    plan_routes,
)

__all__ = [
    "ALLOWED_INTERVAL_MILES",
    "ArrivalEstimate",
    "ArrivalTimeError",
    "ArrivalTiming",
    "CheckpointPlacement",
    "Coordinate",
    "DESTINATION_TOLERANCE_MILES",
    "EARTH_RADIUS_KM",
    "EARTH_RADIUS_MILES",
    "GEOMETRY_MISMATCH_WARNING",
    "GeometryError",
    "GeometryProfile",
    "KM_PER_MILE",
    "KIND_DESTINATION",
    "KIND_INTERVAL",
    "KIND_ORIGIN",
    "METHOD_DISTANCE_INTERPOLATION",
    "METHOD_PROVIDER_SEGMENTS",
    "PlannedCheckpoint",
    "PlannedRoute",
    "ProviderRoute",
    "RoutePlanningError",
    "SegmentTiming",
    "build_checkpoints",
    "coordinate_at_miles",
    "coordinate_sequence",
    "estimate_arrival_times",
    "fraction_along",
    "generate_checkpoints",
    "geojson_linestring",
    "haversine_miles",
    "interval_distances",
    "measure_geometry",
    "normalize_departure",
    "plan_route",
    "plan_routes",
    "quantize_coordinate",
    "quantize_miles",
    "route_arrival_time",
    "to_checkpoint_scores",
    "validate_interval",
    "validate_sequence",
]
