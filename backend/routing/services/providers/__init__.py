"""
Routing/geocoding provider adapters (docs/03 3.2).

The package is the only place that speaks a vendor's language. Domain services
above it consume ``ProviderRoute`` objects, and the API layer below Stage 6
serializes ``ProviderError`` subclasses.

Nothing here imports ``geo``, ``checkpoint_service`` or ``arrival_time_service``
logic: the adapters produce a route shape, and the pure geometry services decide
what to do with it. Likewise, no module in this package may be imported *by*
those services - the dependency only ever points inward.
"""

from __future__ import annotations

from .base import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_RETRY_AFTER_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    GeocodedPlace,
    GeocodingProvider,
    HttpTransport,
    LatLng,
    NoRouteFoundError,
    PlaceNotFoundError,
    ProviderAuthError,
    ProviderClient,
    ProviderConfigError,
    ProviderError,
    ProviderInputError,
    ProviderRateLimitError,
    ProviderRequestRejectedError,
    ProviderResponse,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RouteBatch,
    RoutingProvider,
    UrllibTransport,
    VehicleProfile,
    parse_retry_after,
    redact_url,
)
from .geocoding import (
    DEFAULT_RESULT_LIMIT,
    HereGeocodingProvider,
    build_geocode_params,
    geocode_place_from_item,
    parse_geocode_response,
)
from .here_provider import (
    MAX_ROUTES,
    REQUESTED_ALTERNATIVES,
    TRANSPORT_MODE,
    HereRoutingProvider,
    build_route_params,
    parse_route_response,
)
from .polyline import DecodedPolyline, FlexiblePolylineError, decode_coordinates, decode_polyline

__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_RETRY_AFTER_SECONDS",
    "DEFAULT_RESULT_LIMIT",
    "DEFAULT_TIMEOUT_SECONDS",
    "DecodedPolyline",
    "FlexiblePolylineError",
    "GeocodedPlace",
    "GeocodingProvider",
    "HereGeocodingProvider",
    "HereRoutingProvider",
    "HttpTransport",
    "LatLng",
    "MAX_ROUTES",
    "NoRouteFoundError",
    "PlaceNotFoundError",
    "ProviderAuthError",
    "ProviderClient",
    "ProviderConfigError",
    "ProviderError",
    "ProviderInputError",
    "ProviderRateLimitError",
    "ProviderRequestRejectedError",
    "ProviderResponse",
    "ProviderResponseError",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "REQUESTED_ALTERNATIVES",
    "RouteBatch",
    "RoutingProvider",
    "TRANSPORT_MODE",
    "UrllibTransport",
    "VehicleProfile",
    "build_geocode_params",
    "build_route_params",
    "decode_coordinates",
    "decode_polyline",
    "geocode_place_from_item",
    "parse_geocode_response",
    "parse_retry_after",
    "parse_route_response",
    "redact_url",
]
