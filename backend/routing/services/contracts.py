"""
Vendor-agnostic contract types shared across the routing stack.

The structured error hierarchy (docs/05 5.4: ``{"error": {"code", "message",
"details"}}``) and the validated coordinate value live here rather than inside
the HTTP adapter package, so domain services can raise and inspect them
without importing from the adapter layer - the boundary that
``routing.tests.test_here_provider.ProviderBoundary`` enforces. The adapter
package re-exports every name, so existing import paths keep working.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


# --------------------------------------------------------------------------
# Structured provider errors
# --------------------------------------------------------------------------


class ProviderError(Exception):
    """Base class for every failure that originates outside the application.

    ``code`` and ``http_status`` are the API contract values from docs/05 5.4, so
    a view can serialize the failure without inspecting the exception type.
    ``details`` is always safe to show: it carries provider diagnostics
    (status, provider code, correlation id) and never a credential.
    """

    code = "PROVIDER_ERROR"
    http_status = 502
    retryable = False

    def __init__(self, message: str, *, details: Mapping | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict = dict(details or {})

    def to_payload(self) -> dict:
        """The doc 5.4 error body fragment for this failure."""
        return {"code": self.code, "message": self.message, "details": self.details}


class ProviderConfigError(ProviderError):
    """The provider cannot be called at all: no key, or no usable configuration."""

    code = "ROUTING_PROVIDER_NOT_CONFIGURED"
    http_status = 503


class ProviderAuthError(ProviderError):
    """The provider refused the credential it was given (HTTP 401/403).

    Deliberately **not** a :class:`ProviderConfigError`: a key was present and
    was sent, so telling an operator to go and configure one would be wrong.
    It keeps the same 503 status - the caller can do nothing about it - but a
    distinct code, so production logs can separate "no credential" from
    "credential refused".
    """

    code = "ROUTING_PROVIDER_AUTH_FAILED"
    http_status = 503


class ProviderInputError(ProviderError):
    """TruckSafe's own guard refused the call before anything was sent.

    An out-of-range coordinate, a naive departure time, a blank geocode query:
    this is the *application* validation case and the only one that keeps the
    user-facing ``VALIDATION_ERROR`` / 400 contract.
    """

    code = "VALIDATION_ERROR"
    http_status = 400


class ProviderRequestRejectedError(ProviderError):
    """The provider answered HTTP 400: the request *we built* was refused.

    This is not user-input validation. A 400 from the upstream means the
    adapter produced something the provider could not parse - our bug, a
    deprecated parameter or a provider vocabulary change - so it is reported as
    an upstream failure rather than blaming the caller's form.
    """

    code = "PROVIDER_REQUEST_REJECTED"
    http_status = 502


class NoRouteFoundError(ProviderError):
    """The provider answered correctly but returned no drivable route."""

    code = "NO_ROUTE_FOUND"
    http_status = 404


class PlaceNotFoundError(ProviderError):
    """Geocoding produced no candidate for the query."""

    code = "PLACE_NOT_FOUND"
    http_status = 404


class ProviderRateLimitError(ProviderError):
    """The provider rate-limited us (HTTP 429)."""

    code = "ROUTING_PROVIDER_RATE_LIMIT"
    http_status = 429
    retryable = True


class ProviderUnavailableError(ProviderError):
    """The provider is reachable but failing (HTTP 5xx, network trouble)."""

    code = "ROUTING_PROVIDER_UNAVAILABLE"
    http_status = 502
    retryable = True


class ProviderTimeoutError(ProviderUnavailableError):
    """The provider did not answer within the configured timeout."""


class ProviderResponseError(ProviderUnavailableError):
    """The provider answered, but the payload cannot be trusted.

    Malformed JSON, missing required fields or an unusable geometry all land
    here. Retrying a payload we cannot parse would only repeat the failure, so
    this one is not retryable.
    """

    retryable = False


# --------------------------------------------------------------------------
# Validated coordinate value
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LatLng:
    """A validated WGS84 coordinate pair, in the order the domain uses."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        for name, value, low, high in (
            ("latitude", self.latitude, -90.0, 90.0),
            ("longitude", self.longitude, -180.0, 180.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ProviderInputError(f"{name} must be a number")
            if not low <= float(value) <= high:
                raise ProviderInputError(
                    f"{name} {value} is outside [{low}, {high}]"
                )

    def here(self) -> str:
        """HERE's ``{lat},{lng}`` place format, 6 decimals (~0.1 m)."""
        return f"{round(float(self.latitude), 6)},{round(float(self.longitude), 6)}"


__all__ = [
    "LatLng",
    "NoRouteFoundError",
    "PlaceNotFoundError",
    "ProviderAuthError",
    "ProviderConfigError",
    "ProviderError",
    "ProviderInputError",
    "ProviderRateLimitError",
    "ProviderRequestRejectedError",
    "ProviderResponseError",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
]
