"""
HERE Routing API v8 adapter (docs/03 3.2-3.3, docs/06 6.1).

Vendor-specific code stays in this file: the rest of TruckSafe talks to
``RoutingProvider.get_route_alternatives(origin, destination, departure_time,
vehicle_profile)`` and receives ready-made ``ProviderRoute`` objects, which
``routing.services.route_service.plan_route()`` already knows how to sample.

Request shape (documented parameters only, verified against the v8 API
reference - note that the reference spells the departure parameter
``departureTime``, and that geometry/section totals come from ``return``):

    GET https://router.hereapi.com/v8/routes
        ?transportMode=truck
        &origin=40.7128,-74.006
        &destination=42.3601,-71.0589
        &departureTime=2026-12-10T13:00:00Z
        &alternatives=2
        &return=polyline,summary
        &apiKey=[REDACTED]

* ``transportMode=truck`` - truck network rules, not a car profile.
* ``alternatives=2`` - alternatives *in addition to* the primary route, so the
  response is expected to carry up to three routes (docs/06 6.1 asks for three).
* ``return=polyline,summary`` - the flexible-polyline shape plus the per-section
  ``length``/``duration`` totals v8 requires callers to sum.
* **No vehicle dimensions.** docs/06 6.1 states the brief never specifies
  height, width, axle count or gross weight, so none are invented here:
  ``VehicleProfile`` contributes parameters only when a caller supplies them
  after an explicit product decision.

Unit conversions happen once, at this boundary (docs/02 2.6): section ``length``
is metres -> miles, section ``duration`` is seconds -> cumulative seconds, and
the decoded ``(lat, lng)`` vertices are reordered to the ``[lng, lat]`` pairs the
geometry service and GeoJSON require.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from ..arrival_time_service import SegmentTiming
from ..route_service import ProviderRoute
from .base import (
    LatLng,
    NoRouteFoundError,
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
    require_text,
    seconds_to_int,
    utc_timestamp,
)
from .polyline import FlexiblePolylineError, decode_polyline

HERE_BASE_URL = "https://router.hereapi.com/v8"
ROUTE_PATH = "/routes"

#: docs/06 6.1: use the truck profile rather than a passenger-car profile.
TRANSPORT_MODE = "truck"

#: HERE counts alternatives *beside* the primary route: 2 requested -> 3 routes.
REQUESTED_ALTERNATIVES = 2
MAX_ROUTES = 3

#: Documented ``return`` attributes: geometry plus per-section totals.
RETURN_ATTRIBUTES = ("polyline", "summary")

#: A single-vertex section cannot describe a travelled line.
MIN_SECTION_VERTICES = 2

#: HERE v8 HTTP statuses -> structured TruckSafe errors. 401/403 are a refused
#: credential (distinct from "no credential configured"), 400 is a rejection of
#: the request *this adapter built* rather than bad user input, 404 means "no
#: route for these places", 429 is a rate limit and 5xx is unavailable.
HERE_STATUS_MAP = {
    400: ProviderRequestRejectedError,
    401: ProviderAuthError,
    403: ProviderAuthError,
    404: NoRouteFoundError,
    429: ProviderRateLimitError,
    500: ProviderUnavailableError,
    502: ProviderUnavailableError,
    503: ProviderUnavailableError,
    504: ProviderUnavailableError,
}

#: Codes that mean "your credentials are not usable" rather than "try again".
AUTHENTICATION_STATUSES = (401, 403)


def build_route_params(
    origin: LatLng,
    destination: LatLng,
    departure_time: datetime,
    vehicle_profile: VehicleProfile | None = None,
    alternatives: int = REQUESTED_ALTERNATIVES,
) -> dict[str, str]:
    """The documented query parameters for one truck routing request.

    Pure and side-effect free so a test can assert the contract without a
    transport: the key is added by :class:`ProviderClient` at send time.
    """
    if not isinstance(alternatives, int) or isinstance(alternatives, bool):
        raise ProviderInputError(
            f"alternatives must be an integer, got {alternatives!r}"
        )
    if not 0 <= alternatives <= 6:
        # HERE accepts 0-6; anything else is our bug, not the provider's.
        raise ProviderInputError(
            f"alternatives must be between 0 and 6, got {alternatives}"
        )

    params: dict[str, str] = {
        "transportMode": TRANSPORT_MODE,
        "origin": origin.here(),
        "destination": destination.here(),
        "departureTime": utc_timestamp(departure_time, label="departure time"),
        "alternatives": str(alternatives),
        "return": ",".join(RETURN_ATTRIBUTES),
    }
    profile = vehicle_profile or VehicleProfile()
    params.update(profile.to_params())
    return params


def _decode_section_geometry(raw: object, label: str) -> tuple[tuple[float, float], ...]:
    """Decode one section polyline into ``(lat, lng)`` vertices."""
    polyline = require_text(raw, f"{label} polyline")
    try:
        decoded = decode_polyline(polyline)
    except FlexiblePolylineError as error:
        raise ProviderResponseError(
            f"{label} could not be decoded: {error}"
        ) from error
    if decoded.vertex_count < MIN_SECTION_VERTICES:
        raise ProviderResponseError(
            f"{label} polyline has {decoded.vertex_count} vertices, "
            f"at least {MIN_SECTION_VERTICES} are required"
        )
    return decoded.coordinates


def _section_totals(section: dict, label: str) -> tuple[Decimal, int]:
    """Length in metres and duration in seconds for one section.

    ``summary`` covers the whole section including any pre/post actions;
    ``travelSummary`` is the documented fallback when only the travel portion is
    reported. Neither is present: the section cannot contribute honest totals.
    """
    for key in ("summary", "travelSummary"):
        block = section.get(key)
        if isinstance(block, dict) and block.get("length") is not None:
            meters = Decimal(str(block["length"]))
            seconds = seconds_to_int(
                block.get("duration"), label=f"{label} {key}.duration"
            )
            if meters < 0:
                raise ProviderResponseError(f"{label} {key}.length is negative")
            return meters, seconds
    raise ProviderResponseError(
        f"{label} has no summary length/duration, so the route distance cannot be "
        f"reported honestly"
    )


def _resolve_sections(
    route: dict, payload: dict
) -> list[dict]:
    """Return the section objects of a route.

    v8 embeds section objects in ``routes[].sections``; some responses instead
    list section ids there and carry the objects in a top-level ``sections``
    array. Both shapes are handled, and an unresolvable id is reported rather
    than skipped, because a missing section means missing distance *and* missing
    geometry.
    """
    raw_sections = require_sequence(route.get("sections"), "route sections")
    if not raw_sections:
        raise ProviderResponseError("a HERE route contains no sections")

    catalogue: dict[str, dict] = {}
    published = payload.get("sections")
    if isinstance(published, (list, tuple)):
        for item in published:
            if isinstance(item, dict) and item.get("id"):
                catalogue[str(item["id"])] = item

    resolved: list[dict] = []
    for index, item in enumerate(raw_sections):
        label = f"route section {index + 1}"
        if isinstance(item, str):
            match = catalogue.get(item)
            if match is None:
                raise ProviderResponseError(
                    f"{label} references section '{item}' which the response does "
                    f"not provide"
                )
            resolved.append(match)
            continue
        resolved.append(require_mapping(item, label))
    return resolved


def _merge_geometry(
    parts: list[tuple[tuple[float, float], ...]],
) -> tuple[tuple[tuple[float, float], ...], int]:
    """Concatenate section geometries into one continuous line.

    Adjacent sections repeat their shared junction vertex. Keeping it would add
    a zero-length segment to the route, so an exact repeat is dropped; the rest
    of the line is preserved untouched (docs/06 6.1: normalize the geometry, do
    not redraw it).
    """
    coordinates: list[tuple[float, float]] = []
    dropped = 0
    for part in parts:
        for latitude, longitude in part:
            pair = (longitude, latitude)  # provider lat/lng -> GeoJSON lng/lat
            if coordinates and coordinates[-1] == pair:
                dropped += 1
                continue
            coordinates.append(pair)
    return tuple(coordinates), dropped


def parse_route_response(
    payload: object,
    *,
    alternatives_requested: int = REQUESTED_ALTERNATIVES,
    max_routes: int = MAX_ROUTES,
) -> RouteBatch:
    """Validate and normalize a HERE routing response into ``ProviderRoute``s.

    Raises:
        ProviderResponseError: the payload is not the documented shape, or a
            route lacks the geometry/totals needed to describe it honestly.
        NoRouteFoundError: the provider answered correctly with no route.
    """
    body = require_mapping(payload, "HERE routing response")

    notices: list[str] = []
    for notice in body.get("notices") or ():
        if isinstance(notice, dict):
            code = optional_text(notice, "code")
            text = optional_text(notice, "title") or optional_text(notice, "description")
            notices.append(f"{code}: {text}" if code and text else code or text)
        elif isinstance(notice, str):
            notices.append(notice)

    raw_routes = body.get("routes")
    if raw_routes is None:
        raise ProviderResponseError("HERE routing response has no 'routes' field")
    routes = require_sequence(raw_routes, "'routes'")
    if not routes:
        raise NoRouteFoundError(
            "the routing provider could not find a route between these places",
            details={"notices": list(notices)},
        )

    normalized: list[ProviderRoute] = []
    for position, raw_route in enumerate(routes):
        if len(normalized) >= max_routes:
            notices.append(
                f"HERE returned {len(routes)} routes; only the first "
                f"{max_routes} were used."
            )
            break
        normalized.append(
            _parse_single_route(raw_route, len(normalized) + 1, body, notices)
        )

    if not normalized:
        raise NoRouteFoundError(
            "the routing provider returned no usable route",
            details={"notices": notices},
        )

    return RouteBatch(
        routes=tuple(normalized),
        alternatives_requested=alternatives_requested,
        expected_route_count=max(1, alternatives_requested + 1),
        provider_notices=tuple(notices),
        raw_route_count=len(routes),
    )


def _milestone(miles: Decimal, seconds: int) -> SegmentTiming:
    """One cumulative provider profile point."""
    return SegmentTiming(end_distance_miles=miles, cumulative_seconds=seconds)


def _parse_single_route(
    raw_route: object, route_index: int, payload: dict, notices: list[str]
) -> ProviderRoute:
    """One HERE route -> one ``ProviderRoute`` (geometry, miles, seconds, profile)."""
    route = require_mapping(raw_route, f"route {route_index}")
    sections = _resolve_sections(route, payload)
    label_prefix = f"route {route_index}"

    geometry_parts: list[tuple[tuple[float, float], ...]] = []
    cumulative_meters = Decimal("0")
    cumulative_seconds = 0
    milestones: list[SegmentTiming] = []

    for position, section in enumerate(sections):
        label = f"{label_prefix} section {position + 1}"
        meters, seconds = _section_totals(section, label)

        polyline = section.get("polyline")
        if polyline is None:
            if meters == 0:
                # A pause (stop/wait) has time but no line: add the time, invent
                # no coordinates.
                cumulative_seconds += seconds
                continue
            raise ProviderResponseError(
                f"{label} has no polyline, so the route geometry would be invented"
            )

        geometry_parts.append(_decode_section_geometry(polyline, label))
        cumulative_meters += meters
        cumulative_seconds += seconds

        miles = meters_to_miles(cumulative_meters)
        if milestones and (
            miles <= milestones[-1].end_distance_miles
            or cumulative_seconds <= milestones[-1].cumulative_seconds
        ):
            # Milestones must advance on *both* axes or the ETA service rejects
            # the whole profile, so a non-advancing boundary is folded into the
            # next one instead of being emitted.
            milestones[-1] = _milestone(miles, cumulative_seconds)
        else:
            milestones.append(_milestone(miles, cumulative_seconds))

    if not geometry_parts:
        raise ProviderResponseError(f"{label_prefix} has no route geometry")
    if cumulative_meters <= 0:
        raise ProviderResponseError(
            f"{label_prefix} reports a total length of {cumulative_meters} metres"
        )
    if cumulative_seconds <= 0:
        raise ProviderResponseError(
            f"{label_prefix} reports a total duration of {cumulative_seconds} seconds"
        )

    total_miles = meters_to_miles(cumulative_meters)
    # The final milestone is the route end: pin it to the totals so the ETA
    # service sees a profile that covers 100% of the route.
    if milestones and milestones[-1].end_distance_miles >= total_miles:
        milestones[-1] = _milestone(total_miles, cumulative_seconds)
    else:
        milestones.append(_milestone(total_miles, cumulative_seconds))

    coordinates, dropped = _merge_geometry(geometry_parts)
    if len(coordinates) < MIN_SECTION_VERTICES:
        raise ProviderResponseError(
            f"{label_prefix} geometry collapsed to {len(coordinates)} vertices"
        )
    if dropped:
        notices.append(
            f"{label_prefix}: {dropped} duplicate junction vertices between "
            f"route sections were merged."
        )

    provider_route_id = optional_text(route, "id")
    return ProviderRoute(
        provider="here",
        route_index=route_index,
        coordinates=coordinates,
        # Full precision: rounding to the stored 3 decimals is
        # ``plan_route()``'s single decision point.
        distance_miles=total_miles,
        duration_seconds=cumulative_seconds,
        provider_route_id=provider_route_id,
        segment_timings=tuple(milestones),
    )


class HereRoutingProvider(RoutingProvider, ProviderClient):
    """HERE Routing API v8 over the shared retrying, secret-safe client."""

    provider_name = "HERE routing"
    api_key_setting = "ROUTING_API_KEY"
    base_url_setting = "ROUTING_BASE_URL"
    default_base_url = HERE_BASE_URL
    timeout_setting = "ROUTING_TIMEOUT_SECONDS"
    retries_setting = "ROUTING_MAX_RETRIES"
    missing_key_statement = (
        "Add the key to backend/.env; no routes were fabricated and no "
        "placeholder route was returned."
    )
    status_map = HERE_STATUS_MAP

    def __init__(
        self,
        *,
        alternatives: int = REQUESTED_ALTERNATIVES,
        max_routes: int = MAX_ROUTES,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.alternatives = alternatives
        self.max_routes = max_routes

    def map_error(
        self, status: int, payload: dict, response: ProviderResponse | None = None
    ) -> ProviderError:
        """HERE-specific refinements of the generic status mapping."""
        error = super().map_error(status, payload, response)
        if status in AUTHENTICATION_STATUSES:
            # The key was present and was sent: say so, instead of pointing at a
            # configuration step that has already been done.
            return ProviderAuthError(
                "the routing provider refused the configured API key; the "
                "credential is invalid, expired or out of scope (ROUTING_API_KEY "
                "is set, so this is not a missing-configuration problem)",
                details=error.details,
            )
        if status == 404:
            return NoRouteFoundError(
                "the routing provider could not find a route between these places",
                details=error.details,
            )
        return error

    def get_route_alternatives(
        self,
        origin: LatLng,
        destination: LatLng,
        departure_time: datetime,
        vehicle_profile: VehicleProfile | None = None,
    ) -> RouteBatch:
        """Ask HERE for up to ``max_routes`` truck routes between two points."""
        if not isinstance(origin, LatLng) or not isinstance(destination, LatLng):
            raise ProviderInputError("origin and destination must be LatLng values")
        if origin == destination:
            raise ProviderInputError("origin and destination are the same location")

        params = build_route_params(
            origin,
            destination,
            departure_time,
            vehicle_profile,
            alternatives=self.alternatives,
        )
        payload = self.get_json(ROUTE_PATH, params)
        return parse_route_response(
            payload,
            alternatives_requested=self.alternatives,
            max_routes=self.max_routes,
        )
