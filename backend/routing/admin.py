"""
Read-only admin views for trip debugging.

TruckSafe data is created by the planning API, not by humans, so the admin is
diagnostic only: editing geometry or risk numbers by hand would make stored
results disagree with the provider data that produced them.
"""

from django.contrib import admin

from .models import RouteCheckpoint, RouteOption, Trip


class ReadOnlyAdmin(admin.ModelAdmin):
    """Present records for inspection without allowing edits.

    Every field is rendered read-only, so the admin cannot desynchronise stored
    risk metrics from the provider data that produced them.
    """

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def get_readonly_fields(self, request, obj=None):
        opts = self.model._meta
        names = [field.name for field in opts.fields]
        names += [rel.name for rel in opts.many_to_many]
        return names


@admin.register(Trip)
class TripAdmin(ReadOnlyAdmin):
    list_display = (
        "id",
        "origin_label",
        "destination_label",
        "departure_at",
        "load_weight_lb",
        "checkpoint_interval_miles",
        "created_at",
    )
    list_filter = ("checkpoint_interval_miles",)
    search_fields = ("origin_label", "destination_label")
    ordering = ("-created_at",)


@admin.register(RouteOption)
class RouteOptionAdmin(ReadOnlyAdmin):
    list_display = (
        "route_index",
        "trip",
        "provider",
        "distance_miles",
        "duration_seconds",
        "severe_miles",
        "high_miles",
        "average_risk_score",
        "contains_no_travel",
        "weather_data_complete",
        "is_recommended",
        "ranking_position",
    )
    list_filter = ("provider", "is_recommended", "contains_no_travel", "weather_data_complete")
    list_select_related = ("trip",)
    ordering = ("trip", "route_index")


@admin.register(RouteCheckpoint)
class RouteCheckpointAdmin(ReadOnlyAdmin):
    list_display = (
        "route_option",
        "sequence",
        "kind",
        "distance_from_origin_miles",
        "estimated_arrival_at",
        "weather_status",
        "combined_risk_level",
    )
    list_filter = ("kind", "weather_status", "combined_risk_level")
    list_select_related = ("route_option",)
    ordering = ("route_option", "sequence")
