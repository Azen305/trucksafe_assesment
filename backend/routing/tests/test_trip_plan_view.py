"""
POST /api/v1/trips/plan/ endpoint tests (docs/05 5.1).

The provider boundaries are substituted through the module-level factories in
``routing.services.trip_service``, so a test exercises the full orchestration
(geocode-free request -> HERE routes -> checkpoint weather -> risk -> ranking ->
persistence -> contract response) without any socket.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from routing.models import RouteCheckpoint, RouteOption, Trip
from routing.services.providers.base import (
    NoRouteFoundError,
    ProviderConfigError,
    RouteBatch,
)
from routing.services.route_service import ProviderRoute
from weather.models import CheckpointWeather
from weather.services import (
    WeatherProviderUnavailableError,
    WeatherSample,
)

API = "/api/v1/trips/plan/"

DEPARTURE = datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc)


def plan_body(**overrides) -> dict:
    body = {
        "origin": {"label": "New York, NY", "latitude": 40.7128, "longitude": -74.006},
        "destination": {"label": "Boston, MA", "latitude": 42.3601, "longitude": -71.0589},
        "departure_at": "2026-12-10T13:00:00Z",
        "load_weight_lb": 20000,
        "checkpoint_interval_miles": 10,
    }
    body.update(overrides)
    return body


def one_route_batch(route_index: int = 1) -> RouteBatch:
    """A tiny but complete HERE-shaped alternative: ~3 miles, one hour."""
    route = ProviderRoute(
        provider="here",
        route_index=route_index,
        coordinates=((-74.006, 40.7128), (-72.5, 41.5), (-71.0589, 42.3601)),
        distance_miles=Decimal("3.000"),
        duration_seconds=3600,
        provider_route_id=f"here-{route_index}",
    )
    return RouteBatch(routes=(route,), alternatives_requested=2, expected_route_count=3)


def sample(wind: str, rain: str, snow: str, latitude: float, longitude: float) -> WeatherSample:
    return WeatherSample(
        latitude=latitude,
        longitude=longitude,
        time=DEPARTURE,
        wind_mph=Decimal(wind),
        rain_inches_per_hour=Decimal(rain),
        snow_inches_per_hour=Decimal(snow),
    )


class CalmWeatherStub:
    """Answers every requested point with low-risk conditions."""

    def sample_points(self, points):
        return [sample("12.0", "0.0", "0.0", p[0], p[1]) for p in points]


class StormWeatherStub:
    """Answers every requested point with No-Travel-for-heavy-loads wind."""

    def sample_points(self, points):
        return [sample("50.0", "0.0", "0.0", p[0], p[1]) for p in points]


class DownWeatherStub:
    def sample_points(self, points):
        raise WeatherProviderUnavailableError("the weather provider is down")


class NoRouteStub:
    def get_route_alternatives(self, origin, destination, departure_time, vehicle_profile=None):
        raise NoRouteFoundError("no route")


class OneRouteStub:
    """Always answers with the tiny single-route batch."""

    def get_route_alternatives(self, origin, destination, departure_time, vehicle_profile=None):
        return one_route_batch()


class NotConfiguredStub:
    def get_route_alternatives(self, origin, destination, departure_time, vehicle_profile=None):
        raise ProviderConfigError("ROUTING_API_KEY is not set")


class PlanTripViewTests(TestCase):
    def post(self, body):
        return self.client.post(API, body, content_type="application/json")

    def test_plan_persists_and_matches_the_contract(self):
        with patch(
            "routing.views.default_routing_provider",
            return_value=OneRouteStub(),
        ), patch(
            "routing.services.trip_service.default_weather_provider",
            return_value=CalmWeatherStub(),
        ):
            response = self.post(plan_body())

        self.assertEqual(response.status_code, 201)
        payload = response.json()

        # Contract shape (docs/05 5.1).
        for key in (
            "trip_id", "departure_at", "load_weight_lb",
            "checkpoint_interval_miles", "recommended_route_id",
            "routes", "warnings",
        ):
            self.assertIn(key, payload)
        self.assertTrue(payload["trip_id"])
        self.assertEqual(payload["checkpoint_interval_miles"], 10)
        self.assertEqual(len(payload["routes"]), 1)

        route = payload["routes"][0]
        for key in (
            "id", "route_number", "distance_miles", "duration_seconds",
            "estimated_arrival_at", "geometry", "risk_summary",
            "is_recommended", "ranking_position", "ranking_reason", "checkpoints",
        ):
            self.assertIn(key, route)
        self.assertEqual(route["geometry"]["type"], "LineString")
        self.assertEqual(
            len(route["checkpoints"]), 2  # origin sample + destination endpoint
        )
        checkpoint = route["checkpoints"][0]
        for key in (
            "sequence", "kind", "latitude", "longitude",
            "distance_from_origin_miles", "estimated_arrival_at",
            "weather", "risk", "weather_status",
        ):
            self.assertIn(key, checkpoint)
        self.assertEqual(checkpoint["risk"]["combined"], "low")
        self.assertEqual(checkpoint["weather"]["provider"], "open-meteo")
        self.assertEqual(checkpoint["weather"]["wind_mph"], 12.0)

        self.assertTrue(route["is_recommended"])
        self.assertEqual(payload["recommended_route_id"], route["id"])
        self.assertEqual(route["ranking_position"], 1)

        # Persistence.
        self.assertEqual(Trip.objects.count(), 1)
        stored_route = RouteOption.objects.get(id=route["id"])
        self.assertTrue(stored_route.is_recommended)
        self.assertEqual(stored_route.ranking_position, 1)
        self.assertFalse(stored_route.contains_no_travel)
        self.assertTrue(stored_route.weather_data_complete)
        self.assertEqual(RouteCheckpoint.objects.filter(route_option=stored_route).count(), 2)
        self.assertEqual(CheckpointWeather.objects.count(), 2)
        weather_row = CheckpointWeather.objects.get(
            checkpoint__route_option=stored_route, checkpoint__sequence=1
        )
        self.assertEqual(weather_row.provider, "open-meteo")
        self.assertEqual(weather_row.wind_risk_level, "low")

    def test_load_rule_drives_no_travel_and_no_recommendation(self):
        with patch(
            "routing.views.default_routing_provider",
            return_value=OneRouteStub(),
        ), patch(
            "routing.services.trip_service.default_weather_provider",
            return_value=StormWeatherStub(),
        ):
            response = self.post(plan_body(load_weight_lb=50000))

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertIsNone(payload["recommended_route_id"])
        self.assertTrue(payload.get("no_safe_route_reason"))
        self.assertTrue(all(route["risk_summary"]["contains_no_travel"] for route in payload["routes"]))
        checkpoint = payload["routes"][0]["checkpoints"][0]
        self.assertEqual(checkpoint["risk"]["combined"], "no_travel")
        self.assertEqual(
            checkpoint["load_rule_applied"],
            "wind_45_54_mph_load_over_30000_lb_no_travel",
        )
        stored = RouteOption.objects.first()
        self.assertFalse(stored.is_recommended)

    def test_total_weather_failure_is_a_502_not_a_broken_plan(self):
        with patch(
            "routing.views.default_routing_provider",
            return_value=OneRouteStub(),
        ), patch(
            "routing.services.trip_service.default_weather_provider",
            return_value=DownWeatherStub(),
        ):
            response = self.post(plan_body())

        self.assertEqual(response.status_code, 502)
        error = response.json()["error"]
        self.assertEqual(error["code"], "WEATHER_PROVIDER_UNAVAILABLE")
        # Nothing was half-persisted: sampling precedes any database write.
        self.assertEqual(Trip.objects.count(), 0)

    def test_missing_routing_key_is_reported_as_not_configured(self):
        with patch(
            "routing.views.default_routing_provider",
            return_value=NotConfiguredStub(),
        ):
            response = self.post(plan_body())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "ROUTING_PROVIDER_NOT_CONFIGURED")

    def test_no_route_found_is_a_404(self):
        with patch(
            "routing.views.default_routing_provider",
            return_value=NoRouteStub(),
        ):
            response = self.post(plan_body())
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "NO_ROUTE_FOUND")

    def test_validation_errors_are_400_with_the_contract_code(self):
        cases = [
            plan_body(checkpoint_interval_miles=15),
            plan_body(load_weight_lb=0),
            plan_body(departure_at="2026-12-10T13:00:00"),  # naive
            plan_body(departure_at="not-a-timestamp"),
            plan_body(origin={"latitude": 40.0, "longitude": -74.0}),  # no label
            plan_body(origin={"label": "New York, NY", "latitude": 40.7128, "longitude": -74.006},
                      destination={"label": "New York, NY", "latitude": 40.7128, "longitude": -74.006}),
        ]
        for body in cases:
            with self.subTest(body=body):
                with patch(
                    "routing.views.default_routing_provider",
                    return_value=NotConfiguredStub(),
                ):
                    response = self.post(body)
                self.assertEqual(response.status_code, 400)
                error = response.json()["error"]
                self.assertEqual(error["code"], "VALIDATION_ERROR")
