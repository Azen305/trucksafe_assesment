"""URL routes for the TruckSafe API (docs/05: base path /api/v1/)."""

from django.urls import path

from .views import ForecastCorridorView, PlanTripView, PlacesSearchView

app_name = "routing"

urlpatterns = [
    path("places/search/", PlacesSearchView.as_view(), name="places-search"),
    path("trips/plan/", PlanTripView.as_view(), name="trips-plan"),
    path(
        "trips/<uuid:trip_id>/forecast-corridor/",
        ForecastCorridorView.as_view(),
        name="trips-forecast-corridor",
    ),
]
