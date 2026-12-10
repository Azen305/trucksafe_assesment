"""
Open-Meteo forecast adapter tests (docs/06 6.4-6.5, docs/05 5.3-5.4).

Every test drives the adapter through :class:`FakeTransport`, so no socket is
ever opened and no clock is ever slept on. ``SimpleTestCase`` is used
deliberately: it forbids database access, which proves the weather boundary
(provider integration only, no persistence).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from routing.services.providers.base import (
    ProviderInputError,
    ProviderRateLimitError,
    ProviderRequestRejectedError,
    ProviderResponse,
    ProviderResponseError,
    ProviderUnavailableError,
)
from weather.services.providers.open_meteo import (
    MAX_LOCATIONS_PER_REQUEST,
    OpenMeteoProvider,
    WeatherProviderUnavailableError,
    WeatherRateLimitError,
    WeatherResponseError,
    build_forecast_params,
    parse_forecast_response,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"

DAY = date(2026, 12, 10)


# --------------------------------------------------------------------------
# Test doubles
# --------------------------------------------------------------------------


class FakeTransport:
    """Replay queued responses and record the requests that produced them."""

    def __init__(self, outcomes) -> None:
        self._outcomes = list(outcomes)
        self.requests: list[dict] = []

    def get(self, url: str, params, timeout: float) -> ProviderResponse:
        self.requests.append({"url": url, "params": dict(params), "timeout": timeout})
        if not self._outcomes:
            raise AssertionError("the provider was called more times than queued")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    @property
    def call_count(self) -> int:
        return len(self.requests)

    @property
    def last(self) -> dict:
        return self.requests[-1]


def fixture(name: str) -> object:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def json_response(payload, status: int = 200) -> ProviderResponse:
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    if isinstance(body, str):
        body = body.encode("utf-8")
    return ProviderResponse(status=status, body=body, headers={})


def synthetic_locations_response(params: dict) -> ProviderResponse:
    """A multi-location payload built from the request's own coordinates.

    Every location gets a full day of hourly buckets with deterministic values,
    in the exact order the request listed the coordinates.
    """
    latitudes = str(params["latitude"]).split(",")
    longitudes = str(params["longitude"]).split(",")
    start = date.fromisoformat(params["start_date"])
    end = date.fromisoformat(params["end_date"])
    days = (end - start).days + 1

    locations = []
    for index, (latitude, longitude) in enumerate(zip(latitudes, longitudes)):
        hours = []
        wind, rain, snow = [], [], []
        for day in range(days):
            for hour in range(24):
                stamp = (
                    datetime(start.year, start.month, start.day, hour)
                    + timedelta(days=day)
                ).strftime("%Y-%m-%dT%H:00")
                hours.append(stamp)
                wind.append(round(10.0 + index, 1))
                rain.append(0.0)
                snow.append(0.0)
        locations.append(
            {
                "latitude": float(latitude),
                "longitude": float(longitude),
                "hourly": {
                    "time": hours,
                    "wind_speed_10m": wind,
                    "rain": rain,
                    "snowfall": snow,
                },
            }
        )
    return json_response(locations)


def provider(**kwargs) -> tuple[OpenMeteoProvider, FakeTransport]:
    transport = FakeTransport(kwargs.pop("outcomes"))
    instance = OpenMeteoProvider(
        transport=transport,
        sleeper=lambda seconds: None,
        max_retries=0,
        **kwargs,
    )
    return instance, transport


# --------------------------------------------------------------------------
# Request building
# --------------------------------------------------------------------------


class BuildForecastParamsTests(SimpleTestCase):
    def test_documented_parameters_and_units(self):
        params = build_forecast_params([(40.7128, -74.006), (42.3601, -71.0589)], DAY, DAY)
        self.assertEqual(params["latitude"], "40.712800,42.360100")
        self.assertEqual(params["longitude"], "-74.006000,-71.058900")

    def test_units_and_variables_are_requested_directly(self):
        params = build_forecast_params([(40.0, -74.0)], DAY, DAY)
        self.assertEqual(params["hourly"], "wind_speed_10m,rain,snowfall")
        self.assertEqual(params["wind_speed_unit"], "mph")
        self.assertEqual(params["precipitation_unit"], "inch")
        self.assertEqual(params["timezone"], "UTC")
        self.assertEqual(params["start_date"], "2026-12-10")
        self.assertEqual(params["end_date"], "2026-12-10")

    def test_no_api_key_parameter_is_ever_added(self):
        instance, transport = provider(outcomes=[synthetic_locations_response({
            "latitude": "40.000000", "longitude": "-74.000000",
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })])
        instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 5, 30, tzinfo=timezone.utc))])
        sent = transport.last["params"]
        self.assertNotIn("apiKey", sent)

    def test_rejects_empty_coordinates(self):
        with self.assertRaises(ProviderInputError):
            build_forecast_params([], DAY, DAY)

    def test_rejects_reversed_dates(self):
        with self.assertRaises(ProviderInputError):
            build_forecast_params([(40.0, -74.0)], DAY, date(2026, 12, 9))

    def test_rejects_datetime_instead_of_date(self):
        with self.assertRaises(ProviderInputError):
            build_forecast_params(
                [(40.0, -74.0)],
                datetime(2026, 12, 10, tzinfo=timezone.utc),
                DAY,
            )


# --------------------------------------------------------------------------
# Response parsing
# --------------------------------------------------------------------------


class ParseForecastResponseTests(SimpleTestCase):
    def test_single_object_payload(self):
        payload = fixture("open_meteo_single.json")
        series = parse_forecast_response(payload, [(40.7128, -74.006)])
        self.assertEqual(len(series), 1)
        location = series[(40.7128, -74.006)]
        self.assertEqual(len(location.times), 3)

    def test_multi_location_array_payload(self):
        payload = fixture("open_meteo_multi.json")
        series = parse_forecast_response(payload, [(40.7128, -74.006), (42.3601, -71.0589)])
        self.assertEqual(len(series), 2)

    def test_location_count_mismatch_is_rejected(self):
        payload = fixture("open_meteo_single.json")
        with self.assertRaises(WeatherResponseError):
            parse_forecast_response(payload, [(40.7128, -74.006), (42.0, -71.0)])

    def test_missing_hourly_arrays_are_rejected(self):
        payload = {"latitude": 40.0, "longitude": -74.0}
        with self.assertRaises(WeatherResponseError):
            parse_forecast_response(payload, [(40.0, -74.0)])

    def test_null_and_negative_values_stay_unknown(self):
        payload = fixture("open_meteo_single.json")
        series = parse_forecast_response(payload, [(40.7128, -74.006)])
        location = series[(40.7128, -74.006)]

        first = location.sample_at(datetime(2026, 12, 10, 0, 15, tzinfo=timezone.utc))
        self.assertEqual(first.wind_mph, Decimal("12.4"))
        self.assertTrue(first.is_complete)

        # null wind -> None (never zero), and the hour bucket floors 01:59 -> 01:00
        bucket = location.sample_at(datetime(2026, 12, 10, 1, 59, tzinfo=timezone.utc))
        self.assertIsNone(bucket.wind_mph)
        self.assertEqual(bucket.rain_inches_per_hour, Decimal("0.12"))
        self.assertFalse(bucket.is_complete)
        self.assertTrue(bucket.has_any_value)

        # a negative wind is not a measurement: unusable, never invented
        negative = location.sample_at(datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc))
        self.assertIsNone(negative.wind_mph)
        self.assertEqual(negative.snow_inches_per_hour, Decimal("0.5"))

    def test_sample_outside_coverage_is_none(self):
        payload = fixture("open_meteo_single.json")
        series = parse_forecast_response(payload, [(40.7128, -74.006)])
        location = series[(40.7128, -74.006)]
        beyond = location.sample_at(datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc))
        self.assertIsNone(beyond)


# --------------------------------------------------------------------------
# Orchestration through the shared retrying client
# --------------------------------------------------------------------------


class SamplePointsTests(SimpleTestCase):
    def test_aligned_samples_across_a_chunked_request(self):
        # 21 unique locations -> exactly two requests at the batch cap.
        points = [
            (40.0 + index * 0.01, -74.0 + index * 0.01, datetime(2026, 12, 10, 5, 30, tzinfo=timezone.utc))
            for index in range(MAX_LOCATIONS_PER_REQUEST + 1)
        ]
        first = synthetic_locations_response({
            "latitude": ",".join(f"{40.0 + i * 0.01:.6f}" for i in range(MAX_LOCATIONS_PER_REQUEST)),
            "longitude": ",".join(f"{-74.0 + i * 0.01:.6f}" for i in range(MAX_LOCATIONS_PER_REQUEST)),
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })
        second = synthetic_locations_response({
            "latitude": f"{40.0 + MAX_LOCATIONS_PER_REQUEST * 0.01:.6f}",
            "longitude": f"{-74.0 + MAX_LOCATIONS_PER_REQUEST * 0.01:.6f}",
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })
        instance, transport = provider(outcomes=[first, second])

        samples = instance.sample_points(points)
        self.assertEqual(len(samples), len(points))
        self.assertEqual(transport.call_count, 2)
        # Every point is answered, in order, with its location's values. Each
        # chunk numbers its own locations from zero, so both chunks' first
        # location reports the same wind figure.
        self.assertEqual(samples[0].wind_mph, Decimal("10.0"))
        self.assertEqual(samples[MAX_LOCATIONS_PER_REQUEST - 1].wind_mph, Decimal("29.0"))
        self.assertEqual(samples[-1].wind_mph, Decimal("10.0"))
        for sample in samples:
            self.assertEqual(sample.time.hour, 5)

    def test_duplicate_cells_share_one_location(self):
        response = synthetic_locations_response({
            "latitude": "40.000000", "longitude": "-74.000000",
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })
        instance, transport = provider(outcomes=[response])
        when = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
        samples = instance.sample_points([(40.0, -74.0, when), (40.00001, -74.00001, when)])
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(len(samples), 2)
        self.assertIsNotNone(samples[0])
        self.assertIsNotNone(samples[1])

    def test_time_outside_coverage_is_none_not_invented(self):
        response = synthetic_locations_response({
            "latitude": "40.000000", "longitude": "-74.000000",
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })
        instance, _ = provider(outcomes=[response])
        samples = instance.sample_points([(40.0, -74.0, datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc))])
        self.assertEqual(samples, [None])

    def test_naive_timestamps_are_refused_before_any_network_call(self):
        instance, transport = provider(outcomes=[])
        with self.assertRaises(ProviderInputError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0))])
        self.assertEqual(transport.call_count, 0)

    def test_out_of_range_coordinates_are_refused_before_any_network_call(self):
        instance, transport = provider(outcomes=[])
        with self.assertRaises(ProviderInputError):
            instance.sample_points([(95.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])
        self.assertEqual(transport.call_count, 0)


class ErrorMappingTests(SimpleTestCase):
    """Transport failures surface under the WEATHER_* codes (docs/05 5.4.1)."""

    def test_http_500_maps_to_weather_unavailable(self):
        instance, _ = provider(outcomes=[json_response({"error": True}, status=500)])
        with self.assertRaises(WeatherProviderUnavailableError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_http_429_maps_to_weather_rate_limit(self):
        instance, _ = provider(outcomes=[json_response({}, status=429)])
        with self.assertRaises(WeatherRateLimitError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_http_400_maps_to_request_rejected(self):
        instance, _ = provider(outcomes=[json_response({"error": True}, status=400)])
        with self.assertRaises(ProviderRequestRejectedError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_unparseable_body_maps_to_weather_response_error(self):
        instance, _ = provider(outcomes=[ProviderResponse(status=200, body=b"<html>")] )
        with self.assertRaises(WeatherResponseError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_unreachable_host_maps_to_weather_unavailable(self):
        instance, _ = provider(outcomes=[ProviderUnavailableError("cannot connect")])
        with self.assertRaises(WeatherProviderUnavailableError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_routing_rate_limit_error_is_relabelled(self):
        instance, _ = provider(outcomes=[ProviderRateLimitError("throttled")])
        with self.assertRaises(WeatherRateLimitError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])

    def test_generic_payload_error_is_relabelled(self):
        instance, _ = provider(outcomes=[ProviderResponseError("bad shape")])
        with self.assertRaises(WeatherResponseError):
            instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))])


class KeylessConfigurationTests(SimpleTestCase):
    def test_no_api_key_is_required_or_sent(self):
        instance, transport = provider(outcomes=[synthetic_locations_response({
            "latitude": "40.000000", "longitude": "-74.000000",
            "start_date": "2026-12-10", "end_date": "2026-12-10",
        })])
        samples = instance.sample_points([(40.0, -74.0, datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc))])
        self.assertEqual(len(samples), 1)
        self.assertIsNotNone(samples[0])
        self.assertNotIn("apiKey", transport.last["params"])
