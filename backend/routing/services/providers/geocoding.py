"""
HERE Geocoding adapter (docs/05 5.2, docs/02 2.4).

The frontend sends place *text*; docs/05 5.2 is explicit that the backend must
resolve it before routing. This adapter is the only place that knows HERE's
geocode vocabulary, and it produces the same neutral ``GeocodedPlace`` the
routing adapter and the (future) ``GET /api/v1/places/search/`` endpoint consume.

Request shape, using the documented parameters of the Geocoding & Search API:

    GET https://geocode.search.hereapi.com/v1/geocode
        ?q=125+Berliner+Straße,+Berlin
        &limit=5
        &apiKey=[REDACTED]

Response contract (``OpenSearchGeocodeResponse``): ``{"items": [...]}`` where
each item carries ``title``, ``id``, ``address`` and a ``position``. Results are
already ranked most-likely first, so the adapter preserves that order and never
re-scores candidates.

Boundaries:

* An empty result set is :class:`PlaceNotFoundError` (HTTP 404 upstream) - the
  caller decides whether that is a 404 or a "try again" prompt.
* A candidate without usable coordinates is dropped rather than guessed at; if
  that leaves nothing, it is still ``PlaceNotFoundError``.
* The key falls back to ``ROUTING_API_KEY`` because HERE's routing and geocode
  APIs are provisioned with the same credential; a missing key raises before any
  HTTP call.
"""

from __future__ import annotations

from .base import (
    GeocodedPlace,
    GeocodingProvider,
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
    optional_text,
    require_mapping,
    require_sequence,
)

HERE_GEOCODE_BASE_URL = "https://geocode.search.hereapi.com/v1"
GEOCODE_PATH = "/geocode"

#: docs/05 5.2 suggests a handful of candidates for autocomplete, not a page of
#: results; HERE allows 1-100.
DEFAULT_RESULT_LIMIT = 5
MAX_RESULT_LIMIT = 20
MIN_QUERY_LENGTH = 2

AUTHENTICATION_STATUSES = (401, 403)

HERE_GEOCODE_STATUS_MAP = {
    400: ProviderRequestRejectedError,
    401: ProviderAuthError,
    403: ProviderAuthError,
    404: PlaceNotFoundError,
    429: ProviderRateLimitError,
    500: ProviderUnavailableError,
    502: ProviderUnavailableError,
    503: ProviderUnavailableError,
    504: ProviderUnavailableError,
}


def build_geocode_params(query: str, limit: int = DEFAULT_RESULT_LIMIT) -> dict[str, str]:
    """The documented ``q``/``limit`` pair for one geocode request."""
    if not isinstance(query, str) or len(query.strip()) < MIN_QUERY_LENGTH:
        raise ProviderInputError(
            f"a geocode query needs at least {MIN_QUERY_LENGTH} characters"
        )
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ProviderInputError("geocode limit must be an integer")
    if not 1 <= limit <= MAX_RESULT_LIMIT:
        raise ProviderInputError(
            f"geocode limit must be between 1 and {MAX_RESULT_LIMIT}, got {limit}"
        )
    return {"q": query.strip(), "limit": str(limit)}


def _coordinate(item: dict) -> tuple[float, float] | None:
    """``(lat, lng)`` from a result item, or ``None`` when it has none.

    ``position`` is the pin coordinate HERE recommends; the address object also
    carries a resolved pair, which is the documented fallback for results whose
    geometry is an area rather than a point.
    """
    position = item.get("position")
    if isinstance(position, dict):
        latitude = position.get("lat")
        longitude = position.get("lng")
        if isinstance(latitude, (int, float)) and not isinstance(latitude, bool):
            if isinstance(longitude, (int, float)) and not isinstance(longitude, bool):
                return float(latitude), float(longitude)

    address = item.get("address")
    if isinstance(address, dict):
        latitude = address.get("lat")
        longitude = address.get("lng")
        if isinstance(latitude, (int, float)) and not isinstance(latitude, bool):
            if isinstance(longitude, (int, float)) and not isinstance(longitude, bool):
                return float(latitude), float(longitude)
    return None


def geocode_place_from_item(item: dict) -> GeocodedPlace | None:
    """Map one HERE result item onto the normalized place contract.

    Returns ``None`` when the candidate cannot be placed on a map, so a partial
    payload degrades to fewer suggestions instead of to invented coordinates.
    """
    coordinates = _coordinate(item)
    if coordinates is None:
        return None
    latitude, longitude = coordinates
    if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
        return None

    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    label = optional_text(address, "label") or optional_text(item, "title")
    if not label:
        # An unnamed pin is useless to the UI and suspicious as a payload.
        return None

    return GeocodedPlace(
        label=label,
        latitude=latitude,
        longitude=longitude,
        place_id=optional_text(item, "id"),
        result_type=optional_text(item, "resultType")
        or optional_text(address, "type"),
        country_code=optional_text(address, "countryCode"),
        provider="here",
    )


def parse_geocode_response(payload: object, *, query: str = "") -> tuple[GeocodedPlace, ...]:
    """Validate a geocode answer and return the candidates in provider order.

    Raises:
        ProviderResponseError: the payload is not the documented shape.
        PlaceNotFoundError: nothing matched, or nothing matched *usable*.
    """
    body = require_mapping(payload, "HERE geocode response")
    if "items" not in body:
        raise ProviderResponseError(
            "HERE geocode response has no 'items' field"
        )

    places: list[GeocodedPlace] = []
    for index, item in enumerate(require_sequence(body["items"], "'items'")):
        label = f"geocode result {index + 1}"
        candidate = require_mapping(item, label)
        place = geocode_place_from_item(candidate)
        if place is not None:
            places.append(place)

    if not places:
        raise PlaceNotFoundError(
            "no place matches that search",
            details={"query": query} if query else {},
        )
    return tuple(places)


class HereGeocodingProvider(GeocodingProvider, ProviderClient):
    """HERE geocoding over the shared retrying, secret-safe client."""

    provider_name = "HERE geocoding"
    api_key_setting = "GEOCODING_API_KEY"
    api_key_fallback_setting = "ROUTING_API_KEY"
    base_url_setting = "GEOCODING_BASE_URL"
    default_base_url = HERE_GEOCODE_BASE_URL
    timeout_setting = "GEOCODING_TIMEOUT_SECONDS"
    retries_setting = "GEOCODING_MAX_RETRIES"
    missing_key_statement = (
        "Set ROUTING_API_KEY to let geocoding reuse the routing credential. "
        "No place was invented."
    )
    status_map = HERE_GEOCODE_STATUS_MAP

    def __init__(self, *, limit: int = DEFAULT_RESULT_LIMIT, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.limit = limit

    def map_error(
        self, status: int, payload: dict, response: ProviderResponse | None = None
    ) -> ProviderError:
        """Keep a geocode miss a *404 place* problem, not a provider outage."""
        error = super().map_error(status, payload, response)
        if status in AUTHENTICATION_STATUSES:
            return ProviderAuthError(
                "the geocoding provider refused the configured API key; the "
                "credential is invalid, expired or out of scope (the key is set, "
                "so this is not a missing-configuration problem)",
                details=error.details,
            )
        if status == 404:
            return PlaceNotFoundError(
                "the geocoding provider has no answer for this request",
                details=error.details,
            )
        return error

    def search_places(
        self, query: str, limit: int | None = None
    ) -> tuple[GeocodedPlace, ...]:
        """Ranked place candidates for free text (docs/05 5.2)."""
        effective_limit = self.limit if limit is None else limit
        params = build_geocode_params(query, effective_limit)
        payload = self.get_json(GEOCODE_PATH, params)
        return parse_geocode_response(payload, query=params["q"])

    def geocode(self, query: str) -> GeocodedPlace:
        """The single best candidate, for resolving a form field before routing."""
        return self.search_places(query, limit=1)[0]
