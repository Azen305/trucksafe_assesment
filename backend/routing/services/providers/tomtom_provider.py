"""
TomTom adapters: live-traffic truck routing + geocoding (free developer tier).

Routing: ``GET /routing/1/calculateRoute/{lat,lng:lat,lng}/json`` with
``traffic=true`` and ``travelMode=truck``. ``travelTimeInSeconds`` already
includes live traffic (or predicted traffic when ``departAt`` is in the future),
and ``trafficDelayInSeconds`` says how much of it is congestion.

Geocoding: ``GET /search/2/search/{query}.json``.
"""

from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from ..arrival_time_service import SegmentTiming
from ..route_service import ProviderRoute
from .base import (
    GeocodedPlace,
    GeocodingProvider,
    LatLng,
    NoRouteFoundError,
    PlaceNotFoundError,
    ProviderAuthError,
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
from .geocoding import DEFAULT_RESULT_LIMIT, build_geocode_params

TOMTOM_BASE_URL = "https://api.tomtom.com"
TOMTOM_MAX_ROUTES = 3
#: A departure closer than this is treated as "now" (live traffic).
LIVE_WINDOW = timedelta(minutes=5)

TOMTOM_STATUS_MAP = {
    400: ProviderRequestRejectedError,
    401: ProviderAuthError,
    403: ProviderAuthError,
    404: ProviderRequestRejectedError,
    429: ProviderRateLimitError,
    500: ProviderUnavailableError,
    502: ProviderUnavailableError,
    503: ProviderUnavailableError,
    504: ProviderUnavailableError,
}


class TomTomRoutingProvider(RoutingProvider, ProviderClient):
    provider_name = "TomTom routing"
    api_key_setting = "TOMTOM_API_KEY"
    api_key_fallback_setting = ""
    api_key_param = "key"
    base_url_setting = "TOMTOM_BASE_URL"
    default_base_url = TOMTOM_BASE_URL
    timeout_setting = "ROUTING_TIMEOUT_SECONDS"
    retries_setting = "ROUTING_MAX_RETRIES"
    status_map = TOMTOM_STATUS_MAP
    missing_key_statement = "Add TOMTOM_API_KEY to backend/.env; no routes were fabricated."

    def __init__(self, *, max_routes: int = TOMTOM_MAX_ROUTES, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.max_routes = max_routes

    def map_error(
        self, status: int, payload: dict, response: ProviderResponse | None = None
    ) -> ProviderError:
        error = super().map_error(status, payload, response)
        detail = payload.get("detailedError") or {}
        message = str(detail.get("message") or payload.get("error") or "")
        if status == 400 and "MAP_MATCH" in str(detail.get("code", "")).upper() + message.upper():
            return NoRouteFoundError(
                "the routing provider could not find a route between these places",
                details=error.details,
            )
        if status == 400 and "no route" in message.lower():
            return NoRouteFoundError(
                "the routing provider could not find a route between these places",
                details=error.details,
            )
        if message:
            error.details["message"] = message
        return error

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

        params: dict[str, object] = {
            "traffic": "true",
            "travelMode": "truck",
            "routeType": "fastest",
            "maxAlternatives": str(self.max_routes - 1),
            "routeRepresentation": "polyline",
            "computeTravelTimeFor": "all",
        }
        if vehicle_profile is not None:
            if vehicle_profile.gross_weight_kg:
                params["vehicleWeight"] = str(vehicle_profile.gross_weight_kg)
            if vehicle_profile.height_cm:
                params["vehicleHeight"] = f"{vehicle_profile.height_cm / 100:.2f}"
            if vehicle_profile.length_cm:
                params["vehicleLength"] = f"{vehicle_profile.length_cm / 100:.2f}"
            if vehicle_profile.width_cm:
                params["vehicleWidth"] = f"{vehicle_profile.width_cm / 100:.2f}"
        if (
            isinstance(departure_time, datetime)
            and departure_time.tzinfo is not None
            and departure_time - datetime.now(timezone.utc) > LIVE_WINDOW
        ):
            params["departAt"] = departure_time.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S+00:00"
            )

        locations = (
            f"{origin.latitude},{origin.longitude}:"
            f"{destination.latitude},{destination.longitude}"
        )
        payload = self.get_json(
            f"/routing/1/calculateRoute/{urllib.parse.quote(locations, safe=',:')}/json",
            params,
        )
        return parse_tomtom_response(payload, max_routes=self.max_routes)


def parse_tomtom_response(payload: object, *, max_routes: int = TOMTOM_MAX_ROUTES) -> RouteBatch:
    body = require_mapping(payload, "TomTom routing response")
    raw_routes = body.get("routes")
    if raw_routes is None:
        raise ProviderResponseError("TomTom routing response has no 'routes' field")
    raw_routes = require_sequence(raw_routes, "'routes'")
    if not raw_routes:
        raise NoRouteFoundError(
            "the routing provider could not find a route between these places"
        )

    routes: list[ProviderRoute] = []
    notices: list[str] = []
    for raw in raw_routes[:max_routes]:
        index = len(routes) + 1
        route = require_mapping(raw, f"route {index}")
        summary = require_mapping(route.get("summary"), f"route {index} summary")
        meters = Decimal(str(summary.get("lengthInMeters")))
        seconds = seconds_to_int(summary.get("travelTimeInSeconds"), label="travel time")
        if meters <= 0 or seconds <= 0:
            raise ProviderResponseError(f"route {index} has zero distance or duration")
        miles = meters_to_miles(meters)

        coordinates: list[tuple[float, float]] = []
        milestones: list[SegmentTiming] = []
        cum_m, cum_s = Decimal("0"), 0
        for leg_no, leg in enumerate(require_sequence(route.get("legs"), "route legs")):
            leg = require_mapping(leg, f"route {index} leg {leg_no + 1}")
            for point in require_sequence(leg.get("points"), "leg points"):
                lat, lng = point.get("latitude"), point.get("longitude")
                if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
                    raise ProviderResponseError("route point has no coordinates")
                pair = (float(lng), float(lat))  # GeoJSON lng/lat
                if not coordinates or coordinates[-1] != pair:
                    coordinates.append(pair)
            leg_summary = leg.get("summary")
            if isinstance(leg_summary, dict) and leg_summary.get("lengthInMeters") is not None:
                cum_m += Decimal(str(leg_summary["lengthInMeters"]))
                cum_s += seconds_to_int(leg_summary.get("travelTimeInSeconds"), label="leg time")
                m = meters_to_miles(cum_m)
                if milestones and (
                    m <= milestones[-1].end_distance_miles
                    or cum_s <= milestones[-1].cumulative_seconds
                ):
                    milestones[-1] = SegmentTiming(end_distance_miles=m, cumulative_seconds=cum_s)
                else:
                    milestones.append(SegmentTiming(end_distance_miles=m, cumulative_seconds=cum_s))
        if len(coordinates) < 2:
            raise ProviderResponseError(f"route {index} geometry has fewer than 2 vertices")
        if milestones:
            milestones[-1] = SegmentTiming(end_distance_miles=miles, cumulative_seconds=seconds)

        delay = summary.get("trafficDelayInSeconds")
        if isinstance(delay, (int, float)) and delay >= 60:
            notices.append(
                f"Route {index}: live traffic adds about {round(delay / 60)} min."
            )
        routes.append(
            ProviderRoute(
                provider="tomtom",
                route_index=index,
                coordinates=tuple(coordinates),
                distance_miles=miles,
                duration_seconds=seconds,
                provider_route_id="",
                segment_timings=tuple(milestones),
            )
        )

    notices.insert(0, "Travel times include TomTom traffic (live now, predicted for later departures).")
    return RouteBatch(
        routes=tuple(routes),
        alternatives_requested=TOMTOM_MAX_ROUTES - 1,
        expected_route_count=TOMTOM_MAX_ROUTES,
        provider_notices=tuple(notices),
        raw_route_count=len(raw_routes),
    )


class TomTomGeocodingProvider(GeocodingProvider, ProviderClient):
    provider_name = "TomTom geocoding"
    api_key_setting = "TOMTOM_API_KEY"
    api_key_param = "key"
    base_url_setting = "TOMTOM_BASE_URL"
    default_base_url = TOMTOM_BASE_URL
    timeout_setting = "GEOCODING_TIMEOUT_SECONDS"
    retries_setting = "GEOCODING_MAX_RETRIES"
    status_map = TOMTOM_STATUS_MAP
    missing_key_statement = "Add TOMTOM_API_KEY to backend/.env. No place was invented."

    def __init__(self, *, limit: int = DEFAULT_RESULT_LIMIT, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.limit = limit

    def search_places(
        self, query: str, limit: int | None = None
    ) -> tuple[GeocodedPlace, ...]:
        params = build_geocode_params(query, self.limit if limit is None else limit)
        path = f"/search/2/search/{urllib.parse.quote(params['q'], safe='')}.json"
        payload = self.get_json(path, {"limit": params["limit"], "idxSet": "Geo,Addr,Str,PAD"})
        body = require_mapping(payload, "TomTom search response")
        places: list[GeocodedPlace] = []
        for item in require_sequence(body.get("results") or [], "'results'"):
            if not isinstance(item, dict):
                continue
            position = item.get("position") or {}
            lat, lng = position.get("lat"), position.get("lon")
            address = item.get("address") if isinstance(item.get("address"), dict) else {}
            label = optional_text(address, "freeformAddress")
            if not (isinstance(lat, (int, float)) and isinstance(lng, (int, float)) and label):
                continue
            country = optional_text(address, "country")
            if country and country not in label:
                label = f"{label}, {country}"
            places.append(
                GeocodedPlace(
                    label=label,
                    latitude=float(lat),
                    longitude=float(lng),
                    place_id=optional_text(item, "id"),
                    result_type=optional_text(item, "type"),
                    country_code=optional_text(address, "countryCode"),
                    provider="tomtom",
                )
            )
        if not places:
            raise PlaceNotFoundError(
                "no place matches that search", details={"query": params["q"]}
            )
        return tuple(places)

    def geocode(self, query: str) -> GeocodedPlace:
        return self.search_places(query, limit=1)[0]
