"""
Routing domain models (docs/04-data-model.md sections 4.1-4.4).

Spatial conventions (docs/04 4.2):
    * SRID 4326 everywhere.
    * ``Point(lng, lat)`` construction order.
    * ``LineStringField`` for route geometry, ``PointField`` for checkpoints.
"""

import uuid

from django.contrib.gis.db import models
from django.core.validators import MinValueValidator
from django.db.models import F, Q

from .enums import (
    ArrivalTimeMethod,
    CheckpointInterval,
    CheckpointKind,
    RouteProvider,
    RiskLevel,
    WeatherStatus,
)


class Trip(models.Model):
    """One user route-planning request (docs/04 4.1)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    origin_label = models.CharField(max_length=255)
    origin_point = models.PointField(srid=4326, spatial_index=True)

    destination_label = models.CharField(max_length=255)
    destination_point = models.PointField(srid=4326, spatial_index=True)

    # Timezone-aware; stored in UTC because settings.USE_TZ is enabled
    # (docs/02 2.6).
    departure_at = models.DateTimeField()

    load_weight_lb = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    checkpoint_interval_miles = models.PositiveSmallIntegerField(
        choices=CheckpointInterval.choices
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.CheckConstraint(
                name="trip_load_weight_lb_positive",
                condition=Q(load_weight_lb__gt=0),
            ),
            models.CheckConstraint(
                name="trip_checkpoint_interval_allowed",
                condition=Q(
                    checkpoint_interval_miles__in=[
                        CheckpointInterval.MILES_10,
                        CheckpointInterval.MILES_25,
                        CheckpointInterval.MILES_50,
                    ]
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"Trip {self.id} ({self.origin_label} -> {self.destination_label})"


class RouteOption(models.Model):
    """One route alternative returned by the routing provider.

    Route-level risk metrics are persisted here (rather than in a separate
    ``RouteRiskSummary`` table) because they are produced together with the
    route and are reproducible from its checkpoints.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    trip = models.ForeignKey(
        Trip,
        on_delete=models.CASCADE,
        related_name="route_options",
    )

    provider = models.CharField(
        max_length=32,
        choices=RouteProvider.choices,
        default=RouteProvider.HERE,
    )
    provider_route_id = models.CharField(max_length=255, blank=True, default="")

    # 1-based alternative index as returned by the provider.
    route_index = models.PositiveSmallIntegerField()

    geometry = models.LineStringField(srid=4326, spatial_index=True)

    distance_miles = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(0)],
    )
    duration_seconds = models.PositiveIntegerField(
        validators=[MinValueValidator(0)],
    )

    # Route arrival estimate; nullable only until scoring has completed.
    estimated_arrival_at = models.DateTimeField(null=True, blank=True)
    arrival_time_method = models.CharField(
        max_length=32,
        choices=ArrivalTimeMethod.choices,
        blank=True,
        default="",
    )

    # --- Risk summary (docs/04 4.1, docs/07 7.6-7.8) ---
    is_recommended = models.BooleanField(default=False)
    contains_no_travel = models.BooleanField(default=False)
    severe_miles = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    high_miles = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    no_travel_miles = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    unknown_miles = models.DecimalField(max_digits=10, decimal_places=3, default=0)

    # Null when the route could not be fully evaluated (docs/04 4.1).
    average_risk_score = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        null=True,
        blank=True,
    )
    weather_data_complete = models.BooleanField(default=False)

    # --- Ranking (docs/07 7.7-7.8) ---
    ranking_position = models.PositiveSmallIntegerField(null=True, blank=True)
    ranking_reason = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["trip", "route_index", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["trip", "route_index"],
                name="route_option_unique_index_per_trip",
            ),
            models.CheckConstraint(
                name="route_option_distance_miles_positive",
                condition=Q(distance_miles__gt=0),
            ),
            models.CheckConstraint(
                name="route_option_duration_positive",
                condition=Q(duration_seconds__gt=0),
            ),
            models.CheckConstraint(
                name="route_option_route_index_positive",
                condition=Q(route_index__gt=0),
            ),
            models.CheckConstraint(
                name="route_option_severe_miles_non_negative",
                condition=Q(severe_miles__gte=0),
            ),
            models.CheckConstraint(
                name="route_option_high_miles_non_negative",
                condition=Q(high_miles__gte=0),
            ),
            models.CheckConstraint(
                name="route_option_no_travel_miles_non_negative",
                condition=Q(no_travel_miles__gte=0),
            ),
            models.CheckConstraint(
                name="route_option_unknown_miles_non_negative",
                condition=Q(unknown_miles__gte=0),
            ),
            models.CheckConstraint(
                name="route_option_average_risk_score_range",
                condition=Q(average_risk_score__gte=0)
                | Q(average_risk_score__isnull=True),
            ),
        ]
        indexes = [
            models.Index(fields=["trip", "is_recommended"], name="route_recommended_idx"),
        ]

    def __str__(self) -> str:
        return f"Route {self.route_index} of trip {self.trip_id}"

    @property
    def risk_category_miles(self):
        """Miles covered by the four attributed risk categories.

        Kept as a property (not a stored column) so it can never drift from the
        underlying fields; used by tests and the API to sanity-check that
        Severe/High/No-Travel/Unknown miles never overlap or double count.
        """
        return (
            F("severe_miles")
            + F("high_miles")
            + F("no_travel_miles")
            + F("unknown_miles")
        )


class RouteCheckpoint(models.Model):
    """A sampled point along a route (docs/04 4.1, docs/06 6.2)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    route_option = models.ForeignKey(
        RouteOption,
        on_delete=models.CASCADE,
        related_name="checkpoints",
    )

    # 0 for the optional origin sample, 1..N for interval checkpoints.
    sequence = models.PositiveSmallIntegerField()
    kind = models.CharField(
        max_length=16,
        choices=CheckpointKind.choices,
        default=CheckpointKind.INTERVAL,
    )

    point = models.PointField(srid=4326, spatial_index=True)

    distance_from_origin_miles = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(0)],
    )
    estimated_arrival_at = models.DateTimeField()

    weather_status = models.CharField(
        max_length=16,
        choices=WeatherStatus.choices,
        default=WeatherStatus.UNAVAILABLE,
    )
    combined_risk_level = models.CharField(
        max_length=16,
        choices=RiskLevel.choices,
        default=RiskLevel.UNKNOWN,
    )

    class Meta:
        ordering = ["route_option", "sequence", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["route_option", "sequence"],
                name="checkpoint_unique_sequence_per_route",
            ),
            models.CheckConstraint(
                name="checkpoint_sequence_non_negative",
                condition=Q(sequence__gte=0),
            ),
            models.CheckConstraint(
                name="checkpoint_distance_non_negative",
                condition=Q(distance_from_origin_miles__gte=0),
            ),
        ]

    def __str__(self) -> str:
        return (
            f"Checkpoint {self.sequence} ({self.kind}) of route "
            f"{self.route_option_id}"
        )

    @property
    def is_counted_as_interval_checkpoint(self) -> bool:
        """Origin samples are deliberately excluded from interval counting."""
        return self.kind != CheckpointKind.ORIGIN
