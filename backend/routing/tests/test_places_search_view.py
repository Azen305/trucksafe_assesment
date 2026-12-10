"""
GET /api/v1/places/search/?q=... endpoint tests (docs/05 5.2).

The HERE geocoding boundary is substituted at ``routing.views`` so the tests
prove the HTTP contract without any socket.
"""

from __future__ import annotations

from unittest.mock import patch

from django.test import SimpleTestCase

from routing.services.providers.base import (
    GeocodedPlace,
    PlaceNotFoundError,
    ProviderConfigError,
    ProviderRateLimitError,
)

API = "/api/v1/places/search/"


def place(label: str = "Boston, MA, USA") -> GeocodedPlace:
    return GeocodedPlace(
        label=label,
        latitude=42.3601,
        longitude=-71.0589,
        place_id="here:af:street:xxx",
        result_type="city",
        country_code="USA",
    )


class SuccessStub:
    limit = 5

    def __init__(self, limit: int | None = None) -> None:
        if limit is not None:
            self.limit = limit

    def search_places(self, query: str, limit: int | None = None):
        return (place(), place("Quincy, MA, USA"))


class MissStub(SuccessStub):
    def search_places(self, query: str, limit: int | None = None):
        raise PlaceNotFoundError("no place matches that search")


class NotConfiguredStub(SuccessStub):
    def search_places(self, query: str, limit: int | None = None):
        raise ProviderConfigError("ROUTING_API_KEY is not set")


class ThrottledStub(SuccessStub):
    def search_places(self, query: str, limit: int | None = None):
        raise ProviderRateLimitError("throttled")


class PlacesSearchViewTests(SimpleTestCase):
    def get(self, query: str):
        return self.client.get(API + query)

    def test_success_returns_normalized_results(self):
        with patch("routing.views.HereGeocodingProvider", SuccessStub):
            response = self.get("?q=boston")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("results", payload)
        self.assertEqual(len(payload["results"]), 2)
        first = payload["results"][0]
        for key in ("label", "latitude", "longitude", "place_id", "provider"):
            self.assertIn(key, first)
        self.assertEqual(first["label"], "Boston, MA, USA")
        self.assertEqual(first["latitude"], 42.3601)
        self.assertEqual(first["provider"], "here")

    def test_missing_or_blank_q_is_a_400(self):
        with patch("routing.views.HereGeocodingProvider", SuccessStub):
            for query in ("", "?q=", "?q=%20%20"):
                with self.subTest(query=query):
                    response = self.get(query)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    def test_non_integer_limit_is_a_400(self):
        with patch("routing.views.HereGeocodingProvider", SuccessStub):
            response = self.get("?q=boston&limit=many")
        self.assertEqual(response.status_code, 400)

    def test_place_not_found_is_a_404(self):
        with patch("routing.views.HereGeocodingProvider", MissStub):
            response = self.get("?q=nowhere")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "PLACE_NOT_FOUND")

    def test_missing_key_is_a_503_not_configured(self):
        with patch("routing.views.HereGeocodingProvider", NotConfiguredStub):
            response = self.get("?q=boston")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["error"]["code"], "ROUTING_PROVIDER_NOT_CONFIGURED"
        )

    def test_rate_limit_is_a_429(self):
        with patch("routing.views.HereGeocodingProvider", ThrottledStub):
            response = self.get("?q=boston")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json()["error"]["code"], "ROUTING_PROVIDER_RATE_LIMIT"
        )
