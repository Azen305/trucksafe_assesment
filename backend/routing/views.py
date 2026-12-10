"""
HTTP boundary for the TruckSafe API (docs/05-api-contract.md).

The views are deliberately thin: they parse query/body input, call one service
function, and translate the provider-layer error hierarchy into the contract's
``{"error": {"code", "message", "details"}}`` envelope with the status the
error already carries (docs/05 5.4). No risk, ranking or provider logic lives
here.
"""

from __future__ import annotations

from django.http import JsonResponse
from rest_framework.views import APIView

from .services.corridor_service import build_forecast_corridor
from .services.providers.base import ProviderError, ProviderInputError
from .services.providers.base import read_configuration
from .services.providers.geocoding import HereGeocodingProvider
from .services.providers.here_provider import HereRoutingProvider
from .services.providers.tomtom_provider import (
    TomTomGeocodingProvider,
    TomTomRoutingProvider,
)
from .services.providers.open_providers import (
    NominatimGeocodingProvider,
    OsrmRoutingProvider,
)
from .services.trip_service import parse_plan_request, plan_trip


# Composition root: the concrete adapter wiring lives here so the domain
# services in ``routing.services`` never import the adapter package
# (ProviderBoundary enforces that boundary).
def _configured(name: str) -> bool:
    return bool(str(read_configuration(name, "") or "").strip())


def _choose(setting: str) -> str:
    """Explicit ``*_PROVIDER`` wins; otherwise TomTom, then HERE, whichever has a
    key; otherwise the keyless OSRM / Nominatim pair."""
    choice = str(read_configuration(setting, "") or "").strip().lower()
    if choice in ("tomtom", "here", "osrm", "osm"):
        return choice
    if _configured("TOMTOM_API_KEY"):
        return "tomtom"
    if _configured("ROUTING_API_KEY") or _configured("GEOCODING_API_KEY"):
        return "here"
    return "osrm"


def default_geocoding_provider():
    choice = _choose("GEOCODING_PROVIDER")
    if choice == "tomtom":
        return TomTomGeocodingProvider()
    if choice == "here":
        return HereGeocodingProvider()
    return NominatimGeocodingProvider()


def default_routing_provider():
    choice = _choose("ROUTING_PROVIDER")
    if choice == "tomtom":
        return TomTomRoutingProvider()
    if choice == "here":
        return HereRoutingProvider()
    return OsrmRoutingProvider()


def error_response(error: ProviderError) -> JsonResponse:
    """One provider error -> one contract body (docs/05 5.4)."""
    return JsonResponse({"error": error.to_payload()}, status=error.http_status)


class PlacesSearchView(APIView):
    """GET /api/v1/places/search/?q=... (docs/05 5.2)."""

    def get(self, request):
        try:
            query = (request.query_params.get("q") or "").strip()
            if not query:
                raise ProviderInputError("a non-empty 'q' query parameter is required")
            raw_limit = (request.query_params.get("limit") or "").strip()
            limit: int | None = None
            if raw_limit:
                try:
                    limit = int(raw_limit)
                except ValueError:
                    raise ProviderInputError("'limit' must be an integer") from None

            provider = default_geocoding_provider()
            effective_limit = limit if limit is not None else provider.limit
            places = provider.search_places(query, limit=effective_limit)
            return JsonResponse(
                {
                    "results": [
                        {
                            "label": place.label,
                            "latitude": place.latitude,
                            "longitude": place.longitude,
                            "place_id": place.place_id or None,
                            "provider": place.provider,
                        }
                        for place in places
                    ]
                }
            )
        except ProviderError as error:
            return error_response(error)


class PlanTripView(APIView):
    """POST /api/v1/trips/plan/ (docs/05 5.1)."""

    def post(self, request):
        try:
            plan_request = parse_plan_request(request.data)
            payload = plan_trip(
                plan_request,
                geocoder=default_geocoding_provider(),
                router=default_routing_provider(),
            )
            return JsonResponse(payload, status=201)
        except ProviderError as error:
            return error_response(error)


class ForecastCorridorView(APIView):
    """GET /api/v1/trips/{trip_id}/forecast-corridor/ (docs/05 5.3)."""

    def get(self, request, trip_id):
        try:
            payload = build_forecast_corridor(
                trip_id=trip_id,
                offset_hours=request.query_params.get("offset_hours"),
                route_id=request.query_params.get("route_id") or None,
                variable=request.query_params.get("variable") or "wind",
            )
            return JsonResponse(payload)
        except ProviderError as error:
            return error_response(error)
