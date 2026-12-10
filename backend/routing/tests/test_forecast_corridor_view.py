"""
GET /api/v1/trips/{trip_id}/forecast-corridor/ endpoint tests (docs/05 5.3).

The weather boundary is substituted through
``routing.services.corridor_service.default_weather_provider``; persisted trips
and routes come from the routing test factories.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from routing.tests.factories import make_route, make_trip
from weather.services import WeatherProviderUnavailableError, WeatherSample

CALM = WeatherSample(
    latitude=40.0,
    longitude=-74.0,
    time=timezone.now(),
    wind_mph=Decimal("30.0"),  # HIGH band at any load (35 is Severe)
    rain_inches_per_hour=Decimal("0.30"),  # HIGH band
    snow_inches_per_hour=Decimal("1.5"),  # HIGH band
)


class RecordingWeatherStub:
    """Returns one calm sample per point and records what it was asked."""

    def __init__(self) -> None:
        self.calls: list = []

    def sample_points(self, points):
        self.calls.append(list(points))
        return [CALM for _ in points]


class DownWeatherStub:
    def sample_points(self, points):
        raise WeatherProviderUnavailableError("weather provider down")


class ForecastCorridorViewTests(TestCase):
    def setUp(self) -> None:
        self.trip = make_trip()
        self.route = make_route(self.trip)
        self.stub = RecordingWeatherStub()
        patcher = patch(
            "routing.services.corridor_service.default_weather_provider",
            return_value=self.stub,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, trip_id=None, query: str = "?offset_hours=0"):
        return self.client.get(f"/api/v1/trips/{trip_id or self.trip.id}/forecast-corridor/{query}")

    def test_slice_is_georeferenced_and_classified(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        payload = response.json()

        for key in (
            "trip_id", "offset_hours", "variable", "points",
            "weather_data_complete", "warnings",
        ):
            self.assertIn(key, payload)
        self.assertEqual(payload["trip_id"], str(self.trip.id))
        self.assertEqual(payload["offset_hours"], 0)
        self.assertEqual(payload["variable"], "wind")
        self.assertTrue(payload["points"])

        point = payload["points"][0]
        for key in ("latitude", "longitude", "distance_from_origin_miles", "value", "unit", "level"):
            self.assertIn(key, point)
        self.assertEqual(point["unit"], "mph")
        self.assertEqual(point["value"], 30.0)
        # 30 mph sits in the [25, 35) band -> moderate (docs/07 7.1).
        self.assertEqual(point["level"], "moderate")
        self.assertTrue(payload["weather_data_complete"])
        self.assertEqual(payload["warnings"], [])

    def test_offset_is_interpreted_relative_to_departure(self):
        departure = timezone.now() + timedelta(days=1)
        trip = make_trip(departure_at=departure)
        make_route(trip)
        self.get(trip.id, "?offset_hours=6")
        (points,) = self.stub.calls
        requested_time = points[0][2]
        # The provider is asked for departure + 6h; the hour-bucket floor is the
        # adapter's own concern, so the service hands over the exact moment.
        self.assertEqual(requested_time, departure + timedelta(hours=6))

    def test_combined_variable_reports_levels_without_a_value(self):
        response = self.get(query="?offset_hours=0&variable=combined")
        self.assertEqual(response.status_code, 200)
        point = response.json()["points"][0]
        self.assertIsNone(point["value"])
        self.assertIsNone(point["unit"])
        self.assertEqual(point["level"], "high")  # highest of three HIGH conditions

    def test_unknown_trip_is_a_404(self):
        response = self.get("00000000-0000-0000-0000-000000000000")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "TRIP_NOT_FOUND")

    def test_offset_outside_the_documented_range_is_a_400(self):
        for query in ("?offset_hours=49", "?offset_hours=-1", "?offset_hours=abc", ""):
            with self.subTest(query=query):
                response = self.get(query=query)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    def test_unknown_variable_is_a_400(self):
        response = self.get(query="?offset_hours=0&variable=humidity")
        self.assertEqual(response.status_code, 400)

    def test_route_id_from_another_trip_is_a_400(self):
        other_route = make_route(make_trip())
        response = self.get(query=f"?offset_hours=0&route_id={other_route.id}")
        self.assertEqual(response.status_code, 400)

    def test_route_id_of_the_same_trip_is_accepted(self):
        response = self.get(query=f"?offset_hours=0&route_id={self.route.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["route_id"], str(self.route.id))

    def test_provider_failure_is_a_502_not_an_empty_heatmap(self):
        with patch(
            "routing.services.corridor_service.default_weather_provider",
            return_value=DownWeatherStub(),
        ):
            response = self.get()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.json()["error"]["code"], "WEATHER_PROVIDER_UNAVAILABLE"
        )
