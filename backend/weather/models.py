"""
Weather domain models (docs/04-data-model.md 4.1, docs/06 6.4-6.5).

Only *arrival-time* weather belongs here: the conditions the truck is expected
to experience at each checkpoint. Heatmap forecasts for the departure-relative
0-48h slider are a separate concern and are deliberately not stored in this
table, so the two can never be confused (docs/06 6.3 vs docs/05 5.3).

Null vs zero (docs/06 6.4, docs/10 10.4): a missing provider value stays
``NULL``. It is never coerced to ``0`` and never classified as ``low``.
"""

import uuid

from django.contrib.gis.db import models
from django.core.validators import MinValueValidator
from django.db.models import Q

from routing.enums import RiskLevel
from routing.models import RouteCheckpoint


class CheckpointWeather(models.Model):
    """Normalized forecast values for one checkpoint at its arrival time."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    checkpoint = models.ForeignKey(
        RouteCheckpoint,
        on_delete=models.CASCADE,
        related_name="weather",
    )

    # The arrival timestamp the forecast was selected for, and when it was
    # fetched (docs/05 5.5: provenance for checkpoint detail panels).
    forecast_for = models.DateTimeField()
    fetched_at = models.DateTimeField()

    provider = models.CharField(max_length=32, blank=True, default="")

    # Null means "the provider had no value" - not "no wind/rain/snow".
    wind_mph = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    rain_inches_per_hour = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    snow_inches_per_hour = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    wind_risk_level = models.CharField(
        max_length=16,
        choices=RiskLevel.choices,
        default=RiskLevel.UNKNOWN,
    )
    rain_risk_level = models.CharField(
        max_length=16,
        choices=RiskLevel.choices,
        default=RiskLevel.UNKNOWN,
    )
    snow_risk_level = models.CharField(
        max_length=16,
        choices=RiskLevel.choices,
        default=RiskLevel.UNKNOWN,
    )

    # Set when a documented load rule changed the wind classification
    # (docs/07 7.3) so the UI can explain the adjustment (docs/08 8.5).
    load_rule_applied = models.CharField(max_length=64, blank=True, default="")

    # Provider provenance for diagnostics; kept small and never contains keys.
    raw_provider_payload = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["checkpoint", "forecast_for", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["checkpoint", "forecast_for"],
                name="weather_unique_forecast_time_per_checkpoint",
            ),
            models.CheckConstraint(
                name="weather_wind_mph_non_negative",
                condition=Q(wind_mph__gte=0) | Q(wind_mph__isnull=True),
            ),
            models.CheckConstraint(
                name="weather_rain_non_negative",
                condition=Q(rain_inches_per_hour__gte=0)
                | Q(rain_inches_per_hour__isnull=True),
            ),
            models.CheckConstraint(
                name="weather_snow_non_negative",
                condition=Q(snow_inches_per_hour__gte=0)
                | Q(snow_inches_per_hour__isnull=True),
            ),
        ]

    def __str__(self) -> str:
        return f"Weather for checkpoint {self.checkpoint_id} at {self.forecast_for}"

    @property
    def has_missing_condition(self) -> bool:
        """True when at least one required forecast value is unavailable."""
        return (
            self.wind_mph is None
            or self.rain_inches_per_hour is None
            or self.snow_inches_per_hour is None
        )
