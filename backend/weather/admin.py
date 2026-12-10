"""Read-only admin view for checkpoint forecast records."""

from django.contrib import admin

from routing.admin import ReadOnlyAdmin  # shared diagnostic-only admin base

from .models import CheckpointWeather


@admin.register(CheckpointWeather)
class CheckpointWeatherAdmin(ReadOnlyAdmin):
    list_display = (
        "checkpoint",
        "forecast_for",
        "fetched_at",
        "provider",
        "wind_mph",
        "rain_inches_per_hour",
        "snow_inches_per_hour",
        "wind_risk_level",
        "rain_risk_level",
        "snow_risk_level",
        "load_rule_applied",
    )
    list_filter = (
        "provider",
        "wind_risk_level",
        "rain_risk_level",
        "snow_risk_level",
    )
    list_select_related = ("checkpoint",)
    ordering = ("checkpoint", "forecast_for")
