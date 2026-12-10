"""
Open-Meteo forecast adapter (docs/06 6.4-6.5, docs/05 5.3-5.4).

Vendor-specific weather code stays in this file. The rest of TruckSafe talks to
``OpenMeteoProvider.sample_points(points)`` with ``(latitude, longitude, when)``
tuples and receives aligned :class:`WeatherSample` objects - or ``None`` when a
timestamp is outside the provider's forecast coverage, which the caller must
report as unavailable rather than smooth over (docs/06 6.5).

Request shape (documented parameters only, verified against the Open-Meteo
forecast API reference):

    GET https://api.open-meteo.com/v1/forecast
        ?latitude=40.7128,42.3601
        &longitude=-74.0060,-71.0589
        &hourly=wind_speed_10m,rain,snowfall
        &wind_speed_unit=mph
        &precipitation_unit=inch
        &timezone=UTC
        &start_date=2026-12-10
        &end_date=2026-12-12

* **No API key.** Open-Meteo is free and keyless for non-commercial use, so
  ``requires_api_key`` is ``False`` and no credential is demanded or attached.
* ``wind_speed_unit=mph`` / ``precipitation_unit=inch`` make the provider return
  product units directly (docs/02 2.6: convert at the boundary, document it) -
  no second conversion step can then drift.
* **Interval semantics.** Open-Meteo hourly values are the amount accumulated
  during that hour, so ``rain``/``snowfall`` in inches per one-hour bucket *are*
  inches/hour rates for that bucket. docs/06 6.4 forbids treating interval
  amounts as rates unless the documented interval supports it; a one-hour
  bucket does. The requested hour bucket is the one containing the truck's
  estimated arrival time (docs/06 6.3).
* Multi-location batching: one request carries up to
  ``MAX_LOCATIONS_PER_REQUEST`` comma-separated coordinates, so a full trip
  plan costs a handful of calls instead of one per checkpoint.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from routing.services.providers.base import (
    LatLng,
    ProviderClient,
    ProviderError,
    ProviderInputError,
    ProviderRateLimitError,
    ProviderRequestRejectedError,
    ProviderResponseError,
    ProviderUnavailableError,
)

OPEN_METEO_BASE_URL = "https://api.open-meteo.com/v1"
FORECAST_PATH = "/forecast"

#: Requested hourly variables. ``wind_speed_10m`` is the standard 10 m sustained
#: wind the docs/07 thresholds are written against; gusts are a different
#: measurement and are not substituted.
WIND_VARIABLE = "wind_speed_10m"
RAIN_VARIABLE = "rain"
SNOW_VARIABLE = "snowfall"
HOURLY_VARIABLES = (WIND_VARIABLE, RAIN_VARIABLE, SNOW_VARIABLE)

#: Unit parameters so values arrive in the exact product units (docs/02 2.6).
WIND_SPEED_UNIT = "mph"
PRECIPITATION_UNIT = "inch"
TIMEZONE = "UTC"

#: Coordinates per HTTP request. The provider accepts long comma lists; this cap
#: keeps each payload bounded and retries granular.
MAX_LOCATIONS_PER_REQUEST = 20

#: Two checkpoints closer than ~11 m share one forecast cell anyway, so they
#: share one provider location as well.
DEDUPE_PRECISION = 4


# --------------------------------------------------------------------------
# Structured errors (docs/05 5.4: WEATHER_* codes, distinct from ROUTING_*)
# --------------------------------------------------------------------------


class WeatherProviderUnavailableError(ProviderError):
    """The weather provider cannot be reached or is failing."""

    code = "WEATHER_PROVIDER_UNAVAILABLE"
    http_status = 502


class WeatherRateLimitError(WeatherProviderUnavailableError):
    """The weather provider throttled us (HTTP 429)."""

    code = "WEATHER_PROVIDER_RATE_LIMIT"
    http_status = 429
    retryable = True


class WeatherResponseError(WeatherProviderUnavailableError):
    """The weather provider answered with a payload that cannot be trusted."""

    retryable = False


# --------------------------------------------------------------------------
# Normalized forecast data
# --------------------------------------------------------------------------


def _floor_hour(when: datetime) -> datetime:
    """The UTC hour bucket containing ``when`` (docs/06 6.3)."""
    return when.replace(minute=0, second=0, microsecond=0)


def _to_decimal(value: object) -> Decimal | None:
    """Provider number -> ``Decimal``; anything unusable becomes ``None``.

    ``None`` stays ``None`` (docs/06 6.4: never coerce missing to zero), booleans
    and non-numbers are unusable rather than guessed at, and a negative reading
    is not a measurement - it is dropped so classification reports unknown.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, (int, float, str)):
        try:
            number = Decimal(str(value))
        except Exception:
            return None
    else:
        return None
    if number.is_nan() or number.is_infinite():
        return None
    if number < 0:
        return None
    return number


@dataclass(frozen=True)
class WeatherSample:
    """Normalized conditions at one coordinate for one hour bucket.

    Every field can be ``None``: a missing provider value is unknown, never a
    fabricated zero (docs/06 6.4, docs/10 10.4).
    """

    latitude: float
    longitude: float
    #: The hour bucket (UTC, aware) the values describe.
    time: datetime
    wind_mph: Decimal | None
    rain_inches_per_hour: Decimal | None
    snow_inches_per_hour: Decimal | None

    @property
    def is_complete(self) -> bool:
        return (
            self.wind_mph is not None
            and self.rain_inches_per_hour is not None
            and self.snow_inches_per_hour is not None
        )

    @property
    def has_any_value(self) -> bool:
        return (
            self.wind_mph is not None
            or self.rain_inches_per_hour is not None
            or self.snow_inches_per_hour is not None
        )


class LocationHourlySeries:
    """One location's hourly series, indexable by hour bucket."""

    def __init__(
        self,
        latitude: float,
        longitude: float,
        times: tuple[datetime, ...],
        wind_mph: tuple[Decimal | None, ...],
        rain_inches_per_hour: tuple[Decimal | None, ...],
        snow_inches_per_hour: tuple[Decimal | None, ...],
    ) -> None:
        if not (len(times) == len(wind_mph) == len(rain_inches_per_hour) == len(snow_inches_per_hour)):
            raise WeatherResponseError(
                "an Open-Meteo hourly series has variable arrays of differing lengths"
            )
        self.latitude = latitude
        self.longitude = longitude
        self.times = times
        self.wind_mph = wind_mph
        self.rain_inches_per_hour = rain_inches_per_hour
        self.snow_inches_per_hour = snow_inches_per_hour
        self._index = {bucket: i for i, bucket in enumerate(times)}

    def sample_at(self, when: datetime) -> WeatherSample | None:
        """The hour bucket containing ``when``, or ``None`` outside coverage.

        ``None`` means "the forecast does not reach this moment" - exactly the
        docs/06 6.5 case the caller must surface as unavailable.
        """
        index = self._index.get(_floor_hour(when))
        if index is None:
            return None
        return WeatherSample(
            latitude=self.latitude,
            longitude=self.longitude,
            time=self.times[index],
            wind_mph=self.wind_mph[index],
            rain_inches_per_hour=self.rain_inches_per_hour[index],
            snow_inches_per_hour=self.snow_inches_per_hour[index],
        )


# --------------------------------------------------------------------------
# Request/response plumbing
# --------------------------------------------------------------------------


def _require_dict(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise WeatherResponseError(f"{label} must be an object, got {type(value).__name__}")
    return value


def _require_list(value: object, label: str) -> list:
    if not isinstance(value, list):
        raise WeatherResponseError(f"{label} must be a list, got {type(value).__name__}")
    return value


def _parse_series_time(raw: object, label: str) -> datetime:
    """``"2026-12-10T13:00"`` -> an aware UTC datetime."""
    if not isinstance(raw, str):
        raise WeatherResponseError(f"{label} is not a timestamp string: {raw!r}")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise WeatherResponseError(f"{label} is not an ISO timestamp: {raw!r}") from None
    if parsed.tzinfo is None:
        # ``timezone=UTC`` is requested, so naive stamps are UTC by contract.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def build_forecast_params(
    coordinates: Sequence[tuple[float, float]],
    start_date: date,
    end_date: date,
) -> dict[str, str]:
    """Documented query parameters for one (possibly multi-location) request.

    Pure and side-effect free so a test can assert the contract without a
    transport: this adapter is keyless, so no credential is added at send time.
    """
    if not coordinates:
        raise ProviderInputError("a forecast request needs at least one coordinate")
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise ProviderInputError("start_date must be a calendar date")
    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise ProviderInputError("end_date must be a calendar date")
    if end_date < start_date:
        raise ProviderInputError("end_date cannot be before start_date")

    return {
        "latitude": ",".join(f"{latitude:.6f}" for latitude, _ in coordinates),
        "longitude": ",".join(f"{longitude:.6f}" for _, longitude in coordinates),
        "hourly": ",".join(HOURLY_VARIABLES),
        "wind_speed_unit": WIND_SPEED_UNIT,
        "precipitation_unit": PRECIPITATION_UNIT,
        "timezone": TIMEZONE,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
    }


def parse_forecast_response(
    payload: object,
    requested: Sequence[tuple[float, float]],
) -> dict[tuple[float, float], LocationHourlySeries]:
    """Validate one forecast answer into per-location hourly series.

    A single-location answer is an object; a multi-location answer is a JSON
    array in request order. Both shapes are handled here so callers never see
    the difference.

    Raises:
        WeatherResponseError: the payload is not the documented shape, or the
            provider answered with a different location count than requested.
    """
    if isinstance(payload, dict):
        items = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        raise WeatherResponseError(
            "Open-Meteo forecast response must be an object or an array, "
            f"got {type(payload).__name__}"
        )
    if len(items) != len(requested):
        raise WeatherResponseError(
            f"Open-Meteo answered with {len(items)} location(s) for "
            f"{len(requested)} requested"
        )

    series: dict[tuple[float, float], LocationHourlySeries] = {}
    for position, (item, (latitude, longitude)) in enumerate(zip(items, requested)):
        label = f"Open-Meteo location {position + 1}"
        block = _require_dict(item, label)
        hourly = _require_dict(block.get("hourly"), f"{label} hourly")

        times_raw = _require_list(hourly.get("time"), f"{label} hourly time")
        wind_raw = _require_list(hourly.get(WIND_VARIABLE), f"{label} hourly {WIND_VARIABLE}")
        rain_raw = _require_list(hourly.get(RAIN_VARIABLE), f"{label} hourly {RAIN_VARIABLE}")
        snow_raw = _require_list(hourly.get(SNOW_VARIABLE), f"{label} hourly {SNOW_VARIABLE}")

        times = tuple(_parse_series_time(raw, f"{label} time[{i}]") for i, raw in enumerate(times_raw))
        wind = tuple(_to_decimal(value) for value in wind_raw)
        rain = tuple(_to_decimal(value) for value in rain_raw)
        snow = tuple(_to_decimal(value) for value in snow_raw)

        key = (round(latitude, DEDUPE_PRECISION), round(longitude, DEDUPE_PRECISION))
        series[key] = LocationHourlySeries(
            latitude=latitude,
            longitude=longitude,
            times=times,
            wind_mph=wind,
            rain_inches_per_hour=rain,
            snow_inches_per_hour=snow,
        )
    return series


# --------------------------------------------------------------------------
# Provider interface and the HTTP adapter
# --------------------------------------------------------------------------


class WeatherProvider:
    """Interface: forecast samples for coordinate/time pairs (docs/02 2.4)."""

    def sample_points(
        self, points: Sequence[tuple[float, float, datetime]]
    ) -> list[WeatherSample | None]:
        raise NotImplementedError


class OpenMeteoProvider(WeatherProvider, ProviderClient):
    """Open-Meteo hourly forecasts over the shared retrying client.

    Keyless by design: ``requires_api_key = False`` means ``resolve_api_key``
    returns ``""`` and no ``apiKey`` parameter is ever attached.
    """

    provider_name = "Open-Meteo weather"
    api_key_setting = "WEATHER_API_KEY"
    requires_api_key = False
    base_url_setting = "WEATHER_BASE_URL"
    default_base_url = OPEN_METEO_BASE_URL
    timeout_setting = "WEATHER_TIMEOUT_SECONDS"
    retries_setting = "WEATHER_MAX_RETRIES"
    status_map = {
        400: ProviderRequestRejectedError,
        429: WeatherRateLimitError,
        500: WeatherProviderUnavailableError,
        502: WeatherProviderUnavailableError,
        503: WeatherProviderUnavailableError,
        504: WeatherProviderUnavailableError,
    }

    def get_json(self, path: str, params: dict) -> object:
        """Shared request loop, with failures re-keyed to the WEATHER_* codes.

        A transport hiccup must not reach the API contract wearing a routing
        code, so every retryable base failure is re-labelled as its weather
        equivalent before it escapes (docs/05 5.4.1).
        """
        try:
            return super().get_json(path, params)
        except ProviderResponseError as error:
            raise WeatherResponseError(error.message, details=error.details) from error
        except ProviderRateLimitError as error:
            raise WeatherRateLimitError(error.message, details=error.details) from error
        except ProviderUnavailableError as error:
            if isinstance(error, WeatherProviderUnavailableError):
                raise
            raise WeatherProviderUnavailableError(
                error.message, details=error.details
            ) from error

    def map_error(self, status: int, payload, response=None):
        """Default mapping, with unmapped 5xx kept under the weather code."""
        error = super().map_error(status, payload, response)
        if isinstance(error, ProviderUnavailableError) and not isinstance(
            error, WeatherProviderUnavailableError
        ):
            return WeatherProviderUnavailableError(error.message, details=error.details)
        return error

    def sample_points(
        self, points: Sequence[tuple[float, float, datetime]]
    ) -> list[WeatherSample | None]:
        """Forecast samples aligned with ``points``; ``None`` outside coverage.

        Coordinates are validated (a bad coordinate is user input, so it raises
        the 400 class before any network call), timestamps must be timezone
        aware (docs/02 2.6: no timezone is assumed), locations are deduped and
        batched, and every requested moment is looked up in its location's
        hourly series.
        """
        if not points:
            return []

        normalized: list[tuple[float, float, datetime]] = []
        for position, (latitude, longitude, when) in enumerate(points):
            place = LatLng(float(latitude), float(longitude))
            if not isinstance(when, datetime):
                raise ProviderInputError(
                    f"sample time {position + 1} must be a datetime, got {type(when).__name__}"
                )
            if when.tzinfo is None or when.tzinfo.utcoffset(when) is None:
                raise ProviderInputError(
                    f"sample time {position + 1} must be timezone-aware; "
                    "no timezone is assumed"
                )
            normalized.append((place.latitude, place.longitude, _floor_hour(when)))

        # Dedupe locations, tracking the time window each unique cell must cover.
        windows: dict[tuple[float, float], tuple[datetime, datetime]] = {}
        for latitude, longitude, when in normalized:
            key = (round(latitude, DEDUPE_PRECISION), round(longitude, DEDUPE_PRECISION))
            first, last = windows.get(key, (when, when))
            windows[key] = (min(first, when), max(last, when))

        series: dict[tuple[float, float], LocationHourlySeries] = {}
        keys = list(windows)
        for start in range(0, len(keys), MAX_LOCATIONS_PER_REQUEST):
            chunk = keys[start : start + MAX_LOCATIONS_PER_REQUEST]
            coordinates = [key for key in chunk]
            chunk_first = min(windows[key][0] for key in chunk)
            chunk_last = max(windows[key][1] for key in chunk)
            params = build_forecast_params(
                coordinates, chunk_first.date(), chunk_last.date()
            )
            payload = self.get_json(FORECAST_PATH, params)
            series.update(parse_forecast_response(payload, coordinates))

        samples: list[WeatherSample | None] = []
        for latitude, longitude, when in normalized:
            key = (round(latitude, DEDUPE_PRECISION), round(longitude, DEDUPE_PRECISION))
            location = series.get(key)
            samples.append(location.sample_at(when) if location is not None else None)
        return samples
