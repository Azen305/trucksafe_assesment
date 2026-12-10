"""
Shared domain enums for the routing app.

These choices are the single source of truth for persisted string values.
Risk *semantics* (severity ordering, numeric scores, thresholds) live in
``risk_engine.services`` and are deliberately not defined here so that models
never encode business rules.
"""

from django.db import models


class RiskLevel(models.TextChoices):
    """Combined or per-condition checkpoint risk classification.

    ``unknown`` is a real state: missing weather must never be reported as
    ``low`` (docs/10-ai-coding-instructions.md section 10.4).
    """

    LOW = "low", "Low"
    MODERATE = "moderate", "Moderate"
    HIGH = "high", "High"
    SEVERE = "severe", "Severe"
    NO_TRAVEL = "no_travel", "No Travel"
    UNKNOWN = "unknown", "Unknown"


class WeatherStatus(models.TextChoices):
    """Whether a checkpoint has fully, partially or not at all usable weather."""

    COMPLETE = "complete", "Complete"
    PARTIAL = "partial", "Partial"
    UNAVAILABLE = "unavailable", "Unavailable"


class CheckpointInterval(models.IntegerChoices):
    """Allowed weather sampling intervals in miles (docs/01 section 1.4)."""

    MILES_10 = 10, "10 miles"
    MILES_25 = 25, "25 miles"
    MILES_50 = 50, "50 miles"


class CheckpointKind(models.TextChoices):
    """What a checkpoint row represents along the route.

    ``docs/06`` section 6.2 requires that an optional origin sample is *not*
    counted as a full interval checkpoint, so the distinction is persisted
    instead of being inferred from the sequence number.
    """

    ORIGIN = "origin", "Origin sample"
    INTERVAL = "interval", "Interval checkpoint"
    DESTINATION = "destination", "Destination endpoint"


class ArrivalTimeMethod(models.TextChoices):
    """How a checkpoint estimated arrival time was derived (docs/06 6.3).

    Both values are *estimates*; the field exists so an ETA can be traced back
    to the method that produced it.
    """

    PROVIDER_SEGMENTS = "provider_segments", "Provider segment durations"
    DISTANCE_INTERPOLATION = "distance_interpolation", "Distance interpolation"


class RouteProvider(models.TextChoices):
    """Identifier of the routing provider that produced a route."""

    HERE = "here", "HERE"
    OSRM = "osrm", "OSRM (OpenStreetMap)"
    TOMTOM = "tomtom", "TomTom"
