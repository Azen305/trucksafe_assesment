"""
Shared routing-provider plumbing (docs/02 2.4, docs/03 3.2).

Everything in this module is vendor-agnostic:

* the **error hierarchy** the API layer turns into doc 5.4's structured
  ``{"error": {"code", "message", "details"}}`` body,
* the **HTTP transport seam** that makes every provider call mockable (and that
  owns timeouts and bounded retries so no adapter can forget them),
* the **normalized dataclasses** adapters hand back to the domain services,
* the two **interfaces** doc 2.4 names: ``RoutingProvider`` and
  ``GeocodingProvider``.

Deliberate boundaries:

* No risk classification, no checkpoint placement, no ETA maths. Those live in
  ``risk_engine`` and ``routing/services`` and stay provider-independent.
* No secrets. An API key is injected into the request at the last moment and is
  stripped from every URL that can reach an error message or a log line.
* A missing key raises :class:`ProviderConfigError` **before** any socket is
  opened: routes are never fabricated to keep a request alive.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Callable, Mapping, Sequence

from ..arrival_time_service import SegmentTiming
from ..contracts import (
    LatLng,
    NoRouteFoundError,
    PlaceNotFoundError,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderInputError,
    ProviderRateLimitError,
    ProviderRequestRejectedError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from ..route_service import ProviderRoute

#: Parameter names whose values must never appear in an error message or log.
SECRET_PARAMETERS = ("apiKey", "api_key", "key", "token", "secret")
REDACTED = "[REDACTED]"

#: docs/03 3.5: set HTTP timeouts and bounded retries. A hung provider call must
#: not outlive the user's patience.
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_SECONDS = 0.5
#: A provider may advertise a long wait (HERE can send ``Retry-After: 60``).
#: Honouring it literally would outlive the request budget, so the advertised
#: delay is clamped to this ceiling and the retry cap still applies.
DEFAULT_MAX_RETRY_AFTER_SECONDS = 10.0

#: HTTP statuses worth another attempt: the request was well-formed, the upstream
#: was briefly unable to answer.
RETRYABLE_STATUSES = (429, 500, 502, 503, 504)

METERS_PER_MILE = Decimal("1609.344")
MILES_PER_METER = Decimal("1") / METERS_PER_MILE


# --------------------------------------------------------------------------
# Structured provider errors and the validated coordinate value
# --------------------------------------------------------------------------
# Defined in ``routing.services.contracts`` (vendor-agnostic, importable by
# domain services without touching the adapter package) and re-exported here
# so every adapter keeps one import surface.


@dataclass(frozen=True)
class GeocodedPlace:
    """A normalized place candidate (docs/05 5.2)."""

    label: str
    latitude: float
    longitude: float
    place_id: str = ""
    result_type: str = ""
    country_code: str = ""
    provider: str = "here"


@dataclass(frozen=True)
class VehicleProfile:
    """Optional truck attributes for the routing request.

    docs/06 6.1: the brief does **not** specify dimensions, axle count or gross
    weight, so the default profile contributes **no** vehicle parameters at all -
    TruckSafe routes with ``transportMode=truck`` and provider defaults rather
    than invented numbers. Every field here exists so a later, explicitly
    approved product decision can populate a documented HERE parameter without
    touching the adapter again.
    """

    gross_weight_kg: int | None = None
    current_weight_kg: int | None = None
    height_cm: int | None = None
    length_cm: int | None = None
    width_cm: int | None = None
    axle_count: int | None = None
    category: str | None = None
    engine_type: str | None = None

    def to_params(self) -> dict[str, str]:
        """Documented ``vehicle[...]`` params for the values actually supplied."""
        mapping = {
            "grossWeight": self.gross_weight_kg,
            "currentWeight": self.current_weight_kg,
            "height": self.height_cm,
            "length": self.length_cm,
            "width": self.width_cm,
            "axleCount": self.axle_count,
            "category": self.category,
            "engineType": self.engine_type,
        }
        return {
            f"vehicle[{key}]": str(value)
            for key, value in mapping.items()
            if value is not None and value != ""
        }


DEFAULT_VEHICLE_PROFILE = VehicleProfile()


@dataclass(frozen=True)
class RouteBatch:
    """Everything one routing call produced, including its honesty caveats.

    HERE counts alternatives *in addition to* the primary route, so asking for
    ``alternatives=2`` expects **three** routes back. ``expected_route_count``
    keeps that distinction visible: the shortfall warning compares routes
    returned against routes expected, never against the alternatives number.

    ``fewer_alternatives_warning`` is pre-worded so the orchestration layer can
    surface it without re-deriving provider specifics (docs/06 6.1: show what
    came back and say why it is fewer).
    """

    routes: tuple[ProviderRoute, ...]
    alternatives_requested: int = 0
    expected_route_count: int = 1
    provider_notices: tuple[str, ...] = ()
    raw_route_count: int = 0

    @property
    def route_count(self) -> int:
        return len(self.routes)

    @property
    def fewer_than_expected(self) -> bool:
        return self.route_count < self.expected_route_count

    #: Backwards-friendly alias: the batch fell short of what the request asked.
    @property
    def fewer_alternatives(self) -> bool:
        return self.fewer_than_expected

    @property
    def fewer_alternatives_warning(self) -> str:
        if not self.fewer_than_expected:
            return ""
        missing = self.expected_route_count - self.route_count
        plural = "alternative" if missing == 1 else "alternatives"
        return (
            f"The routing provider returned {self.route_count} route option(s) "
            f"instead of the {self.expected_route_count} expected: {missing} "
            f"{plural} were not available, so only the routes above are shown."
        )

    def warnings(self) -> tuple[str, ...]:
        warning = self.fewer_alternatives_warning
        if not warning:
            return tuple(self.provider_notices)
        return (warning,) + tuple(self.provider_notices)


# --------------------------------------------------------------------------
# URL helpers and the HTTP seam
# --------------------------------------------------------------------------


def redact_url(url: str) -> str:
    """Strip secret query values so a URL is safe to log or show in an error.

    Only the values of :data:`SECRET_PARAMETERS` are replaced; the rest of the
    query is kept byte-for-byte so the line is still comparable with the request
    that produced it.
    """
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    kept: list[str] = []
    for pair in parsed.query.split("&"):
        if not pair:
            continue
        key, _, _value = pair.partition("=")
        kept.append(f"{key}={REDACTED}" if key in SECRET_PARAMETERS else pair)
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, "&".join(kept), parsed.fragment)
    )


def build_url(base_url: str, params: Mapping[str, object]) -> str:
    """Append query parameters; sequences repeat the key, ``None`` is dropped."""
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            pairs.extend((key, str(item)) for item in value)
        else:
            pairs.append((key, str(value)))
    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}{urllib.parse.urlencode(pairs)}" if pairs else base_url


@dataclass(frozen=True)
class ProviderResponse:
    """A transport-neutral HTTP response.

    Non-2xx answers are returned as data rather than raised: the status *is* the
    information the adapter needs to map a structured error.
    """

    status: int
    body: bytes = b""
    headers: Mapping[str, str] | None = None

    def header(self, name: str, default: str = "") -> str:
        if not self.headers:
            return default
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return str(value)
        return default

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace") if self.body else ""

    def json(self, *, context: str = "provider") -> object:
        try:
            return json.loads(self.text() or "null")
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            raise ProviderResponseError(
                f"{context} returned a response that is not valid JSON",
                details={"status": self.status},
            ) from None


class HttpTransport:
    """The single seam automated tests replace (docs/02 2.4: mockable)."""

    def get(
        self, url: str, params: Mapping[str, object], timeout: float
    ) -> ProviderResponse:
        raise NotImplementedError


class UrllibTransport(HttpTransport):
    """Stdlib implementation: no extra dependency for the routing boundary.

    ``urllib`` is used instead of ``requests`` so Stage 4 adds no runtime
    dependency; swapping in ``requests`` later only replaces this class.
    """

    def __init__(self, opener: Callable | None = None) -> None:
        self._opener = opener or urllib.request.urlopen

    def get(
        self, url: str, params: Mapping[str, object], timeout: float
    ) -> ProviderResponse:
        request = urllib.request.Request(
            build_url(url, params),
            method="GET",
            headers={"Accept": "application/json", "User-Agent": "trucksafe-backend"},
        )
        try:
            with self._opener(request, timeout=timeout) as response:
                return ProviderResponse(
                    status=int(getattr(response, "status", 200)),
                    body=response.read(),
                    headers=dict(getattr(response, "headers", {}) or {}),
                )
        except TimeoutError as error:
            raise ProviderTimeoutError(
                f"the provider did not respond within {timeout} seconds",
                details={"url": redact_url(request.full_url), "timeout": timeout},
            ) from error
        except urllib.error.HTTPError as error:
            # An HTTP error status is a real answer: hand it back for mapping.
            body = error.read() if hasattr(error, "read") else b""
            return ProviderResponse(
                status=int(error.code),
                body=body,
                headers=dict(getattr(error, "headers", {}) or {}),
            )
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError):
                raise ProviderTimeoutError(
                    f"the provider did not respond within {timeout} seconds",
                    details={
                        "url": redact_url(request.full_url),
                        "timeout": timeout,
                    },
                ) from error
            raise ProviderUnavailableError(
                f"the provider could not be reached: {reason}",
                details={"url": redact_url(request.full_url)},
            ) from error
        except OSError as error:
            raise ProviderUnavailableError(
                f"the provider could not be reached: {error}",
                details={"url": redact_url(request.full_url)},
            ) from error


# --------------------------------------------------------------------------
# Configuration lookup and the request loop
# --------------------------------------------------------------------------


def read_configuration(name: str, default: object = None) -> object:
    """Read a provider setting from Django settings, then the environment.

    Settings win because Stage 5 centralises provider configuration there; the
    environment fallback keeps this stage usable before that block exists, and
    ``load_dotenv()`` has already run when ``config.settings`` is imported.
    """
    try:  # pragma: no cover - the import is only wrong if Django is unconfigured
        from django.conf import settings

        value = getattr(settings, name, None)
    except Exception:
        value = None
    if value not in (None, ""):
        return value
    value = os.environ.get(name)
    if value not in (None, ""):
        return value
    return default


def _as_float(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_int(value: object, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def parse_retry_after(value: str, *, now: datetime | None = None) -> float | None:
    """Seconds to wait as advertised by a ``Retry-After`` header.

    RFC 9110 allows two forms: a delta in seconds, or an HTTP-date. Both are
    accepted; anything missing, unparseable or negative yields ``None`` so the
    caller falls back to its own backoff rather than trusting a broken header.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    try:  # email.utils rejects garbage instead of silently guessing at it
        deadline = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if deadline is None:
        return None
    if deadline.tzinfo is None:  # HTTP-date is defined in UTC
        deadline = deadline.replace(tzinfo=timezone.utc)
    return (deadline - (now or datetime.now(timezone.utc))).total_seconds()


class ProviderClient:
    """Retry-and-map GET helper shared by every HTTP provider adapter.

    Subclasses declare their own settings names, defaults and status mapping so
    no vendor vocabulary leaks into the callers.
    """

    provider_name = "provider"
    api_key_setting = "PROVIDER_API_KEY"
    api_key_fallback_setting = ""
    base_url_setting = "PROVIDER_BASE_URL"
    default_base_url = ""
    timeout_setting = "PROVIDER_TIMEOUT_SECONDS"
    retries_setting = "PROVIDER_MAX_RETRIES"
    #: Keyless open APIs (Open-Meteo needs no credential) set this to ``False``:
    #: no key is demanded and none is attached to the request.
    requires_api_key = True
    #: Query-string name the credential is sent under (TomTom uses ``key``).
    api_key_param = "apiKey"
    #: Stated in the configuration error so nobody reads a missing key as a
    #: silent success.
    missing_key_statement = "No data was fabricated."
    #: HTTP status -> :class:`ProviderError` subclass.
    status_map: Mapping[int, type[ProviderError]] = {}
    #: Statuses worth retrying; a rate limit is retried only up to the cap.
    retryable_statuses = RETRYABLE_STATUSES

    def __init__(
        self,
        *,
        api_key: str | None = None,
        transport: HttpTransport | None = None,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        backoff_seconds: float | None = None,
        max_retry_after_seconds: float | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._explicit_api_key = api_key
        self.transport = transport or UrllibTransport()
        self.base_url = str(
            base_url
            or read_configuration(self.base_url_setting, self.default_base_url)
            or ""
        ).rstrip("/")
        self.timeout_seconds = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else _as_float(read_configuration(self.timeout_setting), DEFAULT_TIMEOUT_SECONDS)
        )
        self.max_retries = (
            int(max_retries)
            if max_retries is not None
            else _as_int(read_configuration(self.retries_setting), DEFAULT_MAX_RETRIES)
        )
        self.backoff_seconds = (
            float(backoff_seconds)
            if backoff_seconds is not None
            else _as_float(
                read_configuration("PROVIDER_BACKOFF_SECONDS"), DEFAULT_BACKOFF_SECONDS
            )
        )
        self.max_retry_after_seconds = (
            float(max_retry_after_seconds)
            if max_retry_after_seconds is not None
            else _as_float(
                read_configuration("PROVIDER_MAX_RETRY_AFTER_SECONDS"),
                DEFAULT_MAX_RETRY_AFTER_SECONDS,
            )
        )
        self.sleeper = sleeper

    # -- configuration ------------------------------------------------------

    def resolve_api_key(self) -> str:
        """Return the configured key, ``""`` for keyless providers, or raise.

        Precedence is explicit injection, then this provider's own setting, then
        the shared fallback credential (HERE routes and geocodes with one key).
        """
        if not self.requires_api_key:
            return ""
        candidates: list[object] = [
            self._explicit_api_key,
            read_configuration(self.api_key_setting, ""),
        ]
        if self.api_key_fallback_setting:
            candidates.append(read_configuration(self.api_key_fallback_setting, ""))
        for candidate in candidates:
            # A whitespace-only setting is a mistake, not a credential: sending
            # it would produce a confusing 401 instead of a clear 503.
            if candidate and str(candidate).strip():
                return str(candidate).strip()
        expected = self.api_key_setting
        if self.api_key_fallback_setting:
            expected = f"{self.api_key_setting} (or {self.api_key_fallback_setting})"
        raise ProviderConfigError(
            f"{self.provider_name} is not configured: set the "
            f"{expected} environment variable "
            f"(or {self.base_url_setting} for a self-hosted endpoint). "
            f"{self.missing_key_statement}",
            details={"missing": self.api_key_setting},
        )

    # -- request loop -------------------------------------------------------

    def get_json(self, path: str, params: Mapping[str, object]) -> object:
        """GET ``path`` with the secret attached and decode the JSON body."""
        api_key = self.resolve_api_key()
        request_params = dict(params)
        if api_key:
            request_params[self.api_key_param] = api_key
        url = f"{self.base_url}{path}"

        attempts = max(0, self.max_retries) + 1
        last_error: ProviderError | None = None
        for attempt in range(attempts):
            try:
                response = self.transport.get(
                    url, request_params, timeout=self.timeout_seconds
                )
            except ProviderError as error:
                if not getattr(error, "retryable", False) or attempt + 1 >= attempts:
                    raise
                last_error = error
                self._wait(attempt)
                continue

            if 200 <= response.status < 300:
                return response.json(context=self.provider_name)

            error = self.map_response_error(response)
            if not error.retryable or attempt + 1 >= attempts:
                raise error
            last_error = error
            self._wait(attempt, response)

        # Only reachable when every attempt failed while one more was allowed.
        if last_error is not None:
            raise last_error
        raise ProviderUnavailableError(
            f"{self.provider_name} returned no response", details={"url": redact_url(url)}
        )

    def _wait(self, attempt: int, response: ProviderResponse | None = None) -> None:
        """Pause before the next attempt; injectable so tests never really sleep.

        A provider that says ``Retry-After`` knows more about its own throttle
        than our doubling schedule does, so the advertised delay wins - clamped
        to ``max_retry_after_seconds`` so a hostile header cannot hold a request
        open past the budget. Without a header, linear-then-doubling backoff.
        """
        delay = self.retry_delay_seconds(attempt, response)
        if delay > 0:
            self.sleeper(delay)

    def retry_delay_seconds(
        self, attempt: int, response: ProviderResponse | None = None
    ) -> float:
        """The pause this client would take now, as one testable decision."""
        if response is not None:
            advertised = parse_retry_after(response.header("Retry-After"))
            if advertised is not None:
                return min(max(advertised, 0.0), self.max_retry_after_seconds)
        if self.backoff_seconds > 0:
            return self.backoff_seconds * (2**attempt)
        return 0.0

    def map_response_error(self, response: ProviderResponse) -> ProviderError:
        """Turn an HTTP error answer into a structured, secret-free error."""
        try:
            payload = response.json() if response.body else {}
        except ProviderResponseError:
            # A proxy's HTML error page still carries a usable status code.
            # Discarding the provider's prose is better than losing the retry on
            # a transient 5xx, which is exactly when retrying helps.
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return self.map_error(response.status, payload, response)

    def map_error(
        self, status: int, payload: Mapping, response: ProviderResponse | None = None
    ) -> ProviderError:
        """Default mapping: subclass hook plus provider diagnostics."""
        error_class = self.status_map.get(status, ProviderUnavailableError)
        details: dict = {"status": status}
        for key in ("code", "title", "cause", "action", "correlationId", "requestId"):
            value = payload.get(key)
            if value:
                details[key] = str(value)
        if response is not None:
            correlation = response.header("X-Correlation-Id") or response.header(
                "X-Request-Id"
            )
            if correlation:
                details.setdefault("correlationId", correlation)
            # Keep the throttle signal visible after the retries are exhausted:
            # "retry in N seconds" belongs in the operational diagnosis.
            advertised = parse_retry_after(response.header("Retry-After"))
            if advertised is not None:
                details["retryAfterSeconds"] = advertised
        message = (
            f"{self.provider_name} request failed with HTTP {status}"
        )
        if details.get("title"):
            message = f"{message}: {details['title']}"
        return error_class(message, details=details)


# --------------------------------------------------------------------------
# Provider interfaces (docs/02 2.4)
# --------------------------------------------------------------------------


def utc_timestamp(value: datetime, *, label: str = "departure time") -> str:
    """RFC 3339 seconds-precision UTC stamp; naive timestamps are refused."""
    if not isinstance(value, datetime):
        raise ProviderInputError(
            f"{label} must be a datetime, got {type(value).__name__}"
        )
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ProviderInputError(
            f"{label} must be timezone-aware; no timezone is assumed"
        )
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RoutingProvider:
    """Interface: turn an origin/destination into normalized alternatives."""

    def get_route_alternatives(
        self,
        origin: LatLng,
        destination: LatLng,
        departure_time: datetime,
        vehicle_profile: VehicleProfile | None = None,
    ) -> RouteBatch:
        raise NotImplementedError


class GeocodingProvider:
    """Interface: turn free text into candidate places."""

    def search_places(self, query: str, limit: int = 5) -> tuple[GeocodedPlace, ...]:
        raise NotImplementedError


__all__ = [
    "DEFAULT_BACKOFF_SECONDS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_VEHICLE_PROFILE",
    "GeocodedPlace",
    "GeocodingProvider",
    "HttpTransport",
    "LatLng",
    "METERS_PER_MILE",
    "MILES_PER_METER",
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
    "ProviderRoute",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "REDACTED",
    "RETRYABLE_STATUSES",
    "RouteBatch",
    "RoutingProvider",
    "SECRET_PARAMETERS",
    "SegmentTiming",
    "UrllibTransport",
    "VehicleProfile",
    "build_url",
    "meters_to_miles",
    "optional_text",
    "read_configuration",
    "redact_url",
    "require_mapping",
    "require_sequence",
    "require_text",
    "seconds_to_int",
    "utc_timestamp",
]


def meters_to_miles(meters: object) -> Decimal:
    """Exact metre -> mile conversion at the provider boundary (docs/02 2.6).

    HERE reports section length in metres while the product speaks miles. The
    arithmetic stays in :class:`~decimal.Decimal` so no binary-float drift can
    reach the checkpoint mileage the risk engine scores.
    """
    return Decimal(str(meters)) * MILES_PER_METER


def seconds_to_int(seconds: object, *, label: str) -> int:
    """Whole-second durations only: a forecast lookup needs no finer clock."""
    if isinstance(seconds, bool):
        raise ProviderResponseError(f"{label} is not a number: {seconds!r}")
    try:
        value = int(round(float(seconds)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ProviderResponseError(f"{label} is not a number: {seconds!r}") from None
    if value < 0:
        raise ProviderResponseError(f"{label} cannot be negative: {value}")
    return value


def require_mapping(value: object, label: str) -> Mapping:
    if not isinstance(value, dict):
        raise ProviderResponseError(
            f"{label} must be an object, got {type(value).__name__}"
        )
    return value


def require_sequence(value: object, label: str) -> Sequence:
    if not isinstance(value, (list, tuple)) or isinstance(value, (str, bytes)):
        raise ProviderResponseError(
            f"{label} must be a list, got {type(value).__name__}"
        )
    return value


def require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProviderResponseError(f"{label} must be a non-empty string")
    return value


def optional_text(payload: Mapping, key: str, default: str = "") -> str:
    """Read an optional string field without letting ``null`` leak downstream."""
    value = payload.get(key)
    if value is None:
        return default
    return str(value)
