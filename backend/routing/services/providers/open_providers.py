"""
Keyless open-source providers: OSRM routing + Nominatim (OpenStreetMap) geocoding.

These let TruckSafe run with no API key. They implement the same
``RoutingProvider`` / ``GeocodingProvider`` interfaces as the HERE adapters and
return the same normalized objects, so nothing above this package changes.

Honest limits (shown to the caller as provider notices, never hidden):

* OSRM's public demo server routes with the *car* profile: no truck
  restrictions (height, weight, hazmat) are applied, and ``departure_time`` is
  not used (no traffic model). Self-host OSRM with a truck profile and set
  ``ROUTING_BASE_URL`` for production.
* Nominatim's public instance allows ~1 request/second and requires an
  identifying User-Agent. Set ``GEOCODING_BASE_URL`` to self-host or use Photon.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .base import (
    GeocodedPlace,
    GeocodingProvider,
    LatLng,
    NoRouteFoundError,
    PlaceNotFoundError,
    ProviderClient,
    ProviderError,
    ProviderInputError,
    ProviderRateLimitError,
    ProviderRequestRejectedError,
    ProviderResponse,
    ProviderResponseError,
    ProviderUnavailableError,
    RouteBatch,
    RoutingProvider,
    VehicleProfile,
    meters_to_miles,
    optional_text,
    require_mapping,
    require_sequence,
    seconds_to_int,
)
from .geocoding import DEFAULT_RESULT_LIMIT, MAX_RESULT_LIMIT, build_geocode_params
from ..arrival_time_service import SegmentTiming
from ..route_service import ProviderRoute

OSRM_BASE_URL = "https://router.project-osrm.org"
NOMINATIM_BASE_URL = "https://nominatim.openstreetmap.org"
OSRM_MAX_ROUTES = 3


class OsrmRoutingProvider(RoutingProvider, ProviderClient):
    """OSRM ``/route/v1/driving`` with alternatives, GeoJSON geometry."""

    provider_name = "OSRM routing"
    base_url_setting = "ROUTING_BASE_URL"
    default_base_url = OSRM_BASE_URL
    timeout_setting = "ROUTING_TIMEOUT_SECONDS"
    retries_setting = "ROUTING_MAX_RETRIES"
    requires_api_key = False
    status_map = {
        400: ProviderRequestRejectedError,
        429: ProviderRateLimitError,
        500: ProviderUnavailableError,
        502: ProviderUnavailableError,
        503: ProviderUnavailableError,
        504: ProviderUnavailableError,
    }

    def __init__(self, *, max_routes: int = OSRM_MAX_ROUTES, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.max_routes = max_routes

    def map_error(
        self, status: int, payload: dict, response: ProviderResponse | None = None
    ) -> ProviderError:
        # OSRM answers 400 with {"code": "NoRoute"} when nothing connects.
        if payload.get("code") in ("NoRoute", "NoSegment"):
            return NoRouteFoundError(
                "the routing provider could not find a route between these places",
                details={"status": status, "code": str(payload.get("code"))},
            )
        return super().map_error(status, payload, response)

    def get_route_alternatives(
        self,
        origin: LatLng,
        destination: LatLng,
        departure_time: datetime,
        vehicle_profile: VehicleProfile | None = None,
    ) -> RouteBatch:
        if not isinstance(origin, LatLng) or not isinstance(destination, LatLng):
            raise ProviderInputError("origin and destination must be LatLng values")
        if origin == destination:
            raise ProviderInputError("origin and destination are the same location")

        # OSRM takes lng,lat pairs in the path.
        coords = (
            f"{origin.longitude},{origin.latitude};"
            f"{destination.longitude},{destination.latitude}"
        )
        payload = self.get_json(
            f"/route/v1/driving/{coords}",
            {
                "alternatives": "true",
                "overview": "full",
                "geometries": "geojson",
                "steps": "false",
            },
        )
        return parse_osrm_response(payload, max_routes=self.max_routes)


def parse_osrm_response(payload: object, *, max_routes: int = OSRM_MAX_ROUTES) -> RouteBatch:
    body = require_mapping(payload, "OSRM routing response")
    code = body.get("code")
    if code in ("NoRoute", "NoSegment"):
        raise NoRouteFoundError(
            "the routing provider could not find a route between these places"
        )
    if code != "Ok":
        raise ProviderResponseError(f"OSRM routing response has code {code!r}")

    raw_routes = require_sequence(body.get("routes"), "'routes'")
    if not raw_routes:
        raise NoRouteFoundError(
            "the routing provider could not find a route between these places"
        )

    routes: list[ProviderRoute] = []
    for raw in raw_routes[:max_routes]:
        route = require_mapping(raw, f"route {len(routes) + 1}")
        geometry = require_mapping(route.get("geometry"), "route geometry")
        pairs = require_sequence(geometry.get("coordinates"), "route coordinates")
        coordinates: list[tuple[float, float]] = []
        for pair in pairs:
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) < 2
                or not all(isinstance(v, (int, float)) for v in pair[:2])
            ):
                raise ProviderResponseError("route coordinate is not a [lng, lat] pair")
            point = (float(pair[0]), float(pair[1]))  # GeoJSON lng/lat, as HERE path emits
            if not coordinates or coordinates[-1] != point:
                coordinates.append(point)
        if len(coordinates) < 2:
            raise ProviderResponseError("route geometry has fewer than 2 vertices")

        meters = Decimal(str(route.get("distance")))
        seconds = seconds_to_int(route.get("duration"), label="route duration")
        if meters <= 0 or seconds <= 0:
            raise ProviderResponseError("route reports a zero distance or duration")
        miles = meters_to_miles(meters)

        # One milestone per leg keeps the ETA profile honest (cumulative on both axes).
        milestones: list[SegmentTiming] = []
        cum_m, cum_s = Decimal("0"), 0
        for leg in route.get("legs") or ():
            if not isinstance(leg, dict) or leg.get("distance") is None:
                milestones = []
                break
            cum_m += Decimal(str(leg["distance"]))
            cum_s += seconds_to_int(leg.get("duration"), label="leg duration")
            m = meters_to_miles(cum_m)
            if milestones and (
                m <= milestones[-1].end_distance_miles
                or cum_s <= milestones[-1].cumulative_seconds
            ):
                milestones[-1] = SegmentTiming(end_distance_miles=m, cumulative_seconds=cum_s)
            else:
                milestones.append(SegmentTiming(end_distance_miles=m, cumulative_seconds=cum_s))
        if milestones:
            milestones[-1] = SegmentTiming(end_distance_miles=miles, cumulative_seconds=seconds)

        routes.append(
            ProviderRoute(
                provider="osrm",
                route_index=len(routes) + 1,
                coordinates=tuple(coordinates),
                distance_miles=miles,
                duration_seconds=seconds,
                provider_route_id=optional_text(route, "weight_name"),
                segment_timings=tuple(milestones),
            )
        )

    notices = (
        "Routed with OpenStreetMap/OSRM (car profile): no truck restrictions or "
        "live traffic were applied.",
    )
    return RouteBatch(
        routes=tuple(routes),
        alternatives_requested=OSRM_MAX_ROUTES - 1,
        expected_route_count=OSRM_MAX_ROUTES,
        provider_notices=notices,
        raw_route_count=len(raw_routes),
    )


class NominatimGeocodingProvider(GeocodingProvider, ProviderClient):
    """OpenStreetMap Nominatim ``/search``."""

    provider_name = "Nominatim geocoding"
    base_url_setting = "GEOCODING_BASE_URL"
    default_base_url = NOMINATIM_BASE_URL
    timeout_setting = "GEOCODING_TIMEOUT_SECONDS"
    retries_setting = "GEOCODING_MAX_RETRIES"
    requires_api_key = False
    status_map = {
        400: ProviderRequestRejectedError,
        403: ProviderRateLimitError,
        429: ProviderRateLimitError,
        500: ProviderUnavailableError,
        502: ProviderUnavailableError,
        503: ProviderUnavailableError,
        504: ProviderUnavailableError,
    }

    def __init__(self, *, limit: int = DEFAULT_RESULT_LIMIT, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.limit = limit

    def search_places(
        self, query: str, limit: int | None = None
    ) -> tuple[GeocodedPlace, ...]:
        params = build_geocode_params(query, self.limit if limit is None else limit)
        payload = self.get_json(
            "/search",
            {"q": params["q"], "limit": params["limit"], "format": "jsonv2"},
        )
        items = require_sequence(payload, "Nominatim response")
        places: list[GeocodedPlace] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                lat, lng = float(item["lat"]), float(item["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            label = optional_text(item, "display_name")
            if not label or not (-90 <= lat <= 90 and -180 <= lng <= 180):
                continue
            places.append(
                GeocodedPlace(
                    label=label,
                    latitude=lat,
                    longitude=lng,
                    place_id=optional_text(item, "place_id"),
                    result_type=optional_text(item, "type"),
                    country_code=optional_text(item.get("address") or {}, "country_code").upper(),
                    provider="nominatim",
                )
            )
        if not places:
            raise PlaceNotFoundError(
                "no place matches that search", details={"query": params["q"]}
            )
        return tuple(places)

    def geocode(self, query: str) -> GeocodedPlace:
        return self.search_places(query, limit=1)[0]
