"""Test helpers for weather model instances."""

from decimal import Decimal

from django.utils import timezone

from routing.tests.factories import make_checkpoint, make_route
from weather.models import CheckpointWeather


def make_weather(checkpoint=None, **overrides) -> CheckpointWeather:
    if checkpoint is None:
        checkpoint = make_checkpoint(make_route())

    arrival = checkpoint.estimated_arrival_at
    # Open-Meteo publishes hourly values, so the selected instant is the
    # arrival time truncated to the hour.
    forecast_for = arrival.replace(minute=0, second=0, microsecond=0)

    defaults = {
        "checkpoint": checkpoint,
        "forecast_for": forecast_for,
        "fetched_at": timezone.now(),
        "provider": "open-meteo",
        "wind_mph": Decimal("22.000"),
        "rain_inches_per_hour": Decimal("0.0000"),
        "snow_inches_per_hour": Decimal("0.0000"),
    }
    defaults.update(overrides)
    return CheckpointWeather.objects.create(**defaults)
