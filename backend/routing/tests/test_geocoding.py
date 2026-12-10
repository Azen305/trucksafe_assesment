"""
HERE geocoding adapter tests (docs/05 5.2, docs/02 2.4).

No test here opens a socket, reads the real environment or touches the
database: ``SimpleTestCase`` plus an injected transport and sleeper. The
success payload is ``fixtures/here_geocode_candidates.json``, shaped like a
documented ``OpenSearchGeocodeResponse`` (ranked items, ``position``, ``address``
with a label and country code).
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from routing.services.providers.base import (
    GeocodedPlace,
    LatLng,
    ProviderAuthError,
    ProviderConfigError,
    ProviderInputError,
    ProviderRequestRejectedError,
    ProviderResponse,
    ProviderTimeoutError,
)
from routing.services.providers.geocoding import (
    DEFAULT_RESULT_LIMIT,
    GEOCODE_PATH,
    HERE_GEOCODE_BASE_URL,
    MAX_RESULT_LIMIT,
    HereGeocodingProvider,
    build_geocode_params,
    geocode_place_from_item,
    parse_geocode_response,
)
from routing.services.providers.here_provider import build_route_params

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"

#: Throwaway literal, never a real credential; used to prove it cannot leak.
FAKE_KEY = "fake-key-not-a-secret"


class FakeTransport:
    def __init__(self, outcomes) -> None:
        self._outcomes = list(outcomes)
        self.requests: list[dict] = []

    def get(self, url: str, params, timeout: float) -> ProviderResponse:
        self.requests.append({"url": url, "params": dict(params), "timeout": timeout})
        if not self._outcomes:
            raise AssertionError("the provider was called more times than the test queued")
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


def fixture(name: str = "here_geocode_candidates.json") -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def json_response(payload, status: int = 200, headers=None) -> ProviderResponse:
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    if isinstance(body, str):
        body = body.encode("utf-8")
    return ProviderResponse(status=status, body=body, headers=headers or {})


def make_provider(outcomes, *, api_key: str | None = FAKE_KEY, limit: int = DEFAULT_RESULT_LIMIT):
    transport = FakeTransport(outcomes)
    sleeps: list[float] = []
    provider = HereGeocodingProvider(
        api_key=api_key,
        transport=transport,
        base_url="https://geocode.test/v1",
        limit=limit,
        timeout_seconds=3.0,
        max_retries=2,
        backoff_seconds=0.5,
        sleeper=sleeps.append,
    )
    return provider, transport, sleeps


@contextmanager
def no_configured_key():
    with override_settings(ROUTING_API_KEY=None, GEOCODING_API_KEY=None):
        with patch.dict(os.environ, {"ROUTING_API_KEY": "", "GEOCODING_API_KEY": ""}):
            yield


# --------------------------------------------------------------------------
# Request contract
# --------------------------------------------------------------------------


class GeocodeRequestContract(SimpleTestCase):
    def test_uses_the_documented_query_parameters(self):
        self.assertEqual(
            build_geocode_params("Faneuil Hall, Boston"),
            {"q": "Faneuil Hall, Boston", "limit": "5"},
        )

    def test_limit_defaults_to_a_short_suggestion_list(self):
        self.assertEqual(DEFAULT_RESULT_LIMIT, 5)
        self.assertEqual(build_geocode_params("Boston")["limit"], "5")

    def test_query_is_trimmed_not_transformed(self):
        self.assertEqual(build_geocode_params("  Boston, MA  ")["q"], "Boston, MA")

    def test_short_queries_are_rejected_locally(self):
        for query in ("", "  ", "B"):
            with self.subTest(query=query):
                with self.assertRaises(ProviderInputError) as caught:
                    build_geocode_params(query)
                self.assertEqual(caught.exception.code, "VALIDATION_ERROR")
                self.assertEqual(caught.exception.http_status, 400)

    def test_a_short_query_never_reaches_the_provider(self):
        provider, transport, _ = make_provider([json_response(fixture())])

        with self.assertRaises(ProviderInputError):
            provider.search_places("x")

        self.assertEqual(transport.call_count, 0)

    def test_non_string_queries_are_rejected(self):
        for query in (None, 42, ["Boston"]):
            with self.subTest(query=query):
                with self.assertRaises(Exception):
                    build_geocode_params(query)

    def test_limit_bounds_follow_the_documented_range(self):
        self.assertEqual(build_geocode_params("Boston", 1)["limit"], "1")
        self.assertEqual(
            build_geocode_params("Boston", MAX_RESULT_LIMIT)["limit"], str(MAX_RESULT_LIMIT)
        )
        for limit in (0, -1, MAX_RESULT_LIMIT + 1, "5", 2.5, True):
            with self.subTest(limit=limit):
                with self.assertRaises(Exception):
                    build_geocode_params("Boston", limit)

    def test_the_service_is_here_geocoding_and_search(self):
        self.assertEqual(HERE_GEOCODE_BASE_URL, "https://geocode.search.hereapi.com/v1")
        self.assertEqual(GEOCODE_PATH, "/geocode")

    def test_nothing_is_requested_without_a_key(self):
        provider, transport, sleeps = make_provider([], api_key=None)

        with no_configured_key():
            with self.assertRaises(Exception) as caught:
                provider.search_places("Boston, MA")

        self.assertEqual(transport.call_count, 0)
        self.assertEqual(sleeps, [])
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_NOT_CONFIGURED")
        self.assertEqual(caught.exception.http_status, 503)

    def test_the_missing_key_message_says_no_place_was_invented(self):
        provider, _, _ = make_provider([], api_key=None)

        with no_configured_key():
            with self.assertRaises(Exception) as caught:
                provider.search_places("Boston, MA")

        self.assertIn("No place was invented.", str(caught.exception))
        self.assertIn("GEOCODING_API_KEY", str(caught.exception))
        self.assertIn("ROUTING_API_KEY", str(caught.exception))
        self.assertEqual(caught.exception.details, {"missing": "GEOCODING_API_KEY"})


class KeyResolution(SimpleTestCase):
    def test_geocoding_reuses_the_routing_credential(self):
        provider, transport, _ = make_provider(
            [json_response(fixture())], api_key=None
        )

        with override_settings(GEOCODING_API_KEY=None):
            with patch.dict(os.environ, {"ROUTING_API_KEY": "shared-key"}, clear=False):
                with patch.dict(os.environ, {"GEOCODING_API_KEY": ""}):
                    provider.search_places("Boston, MA")

        self.assertEqual(transport.last["params"]["apiKey"], "shared-key")

    def test_a_dedicated_geocode_key_wins_over_the_shared_one(self):
        provider, transport, _ = make_provider([json_response(fixture())], api_key=None)

        with override_settings(GEOCODING_API_KEY=None):
            with patch.dict(
                os.environ,
                {"GEOCODING_API_KEY": "geocode-key", "ROUTING_API_KEY": "shared-key"},
                clear=False,
            ):
                provider.search_places("Boston, MA")

        self.assertEqual(transport.last["params"]["apiKey"], "geocode-key")

    def test_settings_beat_the_environment(self):
        provider, transport, _ = make_provider([json_response(fixture())], api_key=None)

        with override_settings(GEOCODING_API_KEY="from-settings"):
            with patch.dict(os.environ, {"GEOCODING_API_KEY": "from-env"}, clear=False):
                provider.search_places("Boston, MA")

        self.assertEqual(transport.last["params"]["apiKey"], "from-settings")

    def test_explicit_injection_beats_every_setting(self):
        provider, transport, _ = make_provider([json_response(fixture())], api_key="injected")

        with override_settings(GEOCODING_API_KEY="from-settings"):
            provider.search_places("Boston, MA")

        self.assertEqual(transport.last["params"]["apiKey"], "injected")


# --------------------------------------------------------------------------
# Response parsing
# --------------------------------------------------------------------------


class CandidateNormalization(SimpleTestCase):
    def test_candidates_keep_provider_order(self):
        places = parse_geocode_response(fixture())

        self.assertEqual([place.label for place in places], [
            "Faneuil Hall, 1 Faneuil Hall Sq, Boston, MA 02109, USA",
            "New Haven, CT, USA",
        ])
        # The adapter never re-scores: the best match is simply first.
        self.assertEqual(places[0].place_id, "here:cm:poi:12345678")

    def test_a_candidate_is_normalized_into_the_shared_shape(self):
        place = parse_geocode_response(fixture())[0]

        self.assertIsInstance(place, GeocodedPlace)
        self.assertAlmostEqual(place.latitude, 42.3601, places=6)
        self.assertAlmostEqual(place.longitude, -71.0589, places=6)
        self.assertEqual(place.result_type, "poi")
        self.assertEqual(place.country_code, "USA")
        self.assertEqual(place.provider, "here")

    def test_address_coordinates_are_used_when_there_is_no_position(self):
        item = fixture()["items"][1]
        self.assertNotIn("position", item)

        place = geocode_place_from_item(item)

        self.assertAlmostEqual(place.latitude, 41.3083, places=6)
        self.assertAlmostEqual(place.longitude, -72.9279, places=6)
        self.assertEqual(place.result_type, "address")

    def test_title_is_the_label_fallback(self):
        place = geocode_place_from_item(
            {"title": "Somewhere", "position": {"lat": 1.5, "lng": 2.5}}
        )

        self.assertEqual(place.label, "Somewhere")
        self.assertEqual(place.place_id, "")

    def test_result_type_falls_back_to_the_address_type(self):
        place = geocode_place_from_item(
            {"title": "Boston", "address": {"label": "Boston", "type": "city", "lat": 1, "lng": 2}}
        )

        self.assertEqual(place.result_type, "city")

    def test_an_unplaceable_candidate_is_dropped_rather_than_guessed(self):
        # Item 3 of the fixture is an area with no coordinates at all.
        self.assertIsNone(geocode_place_from_item(fixture()["items"][2]))
        self.assertEqual(len(parse_geocode_response(fixture())), 2)

    def test_missing_label_drops_the_candidate(self):
        self.assertIsNone(
            geocode_place_from_item({"position": {"lat": 1.0, "lng": 2.0}})
        )

    def test_out_of_range_coordinates_drop_the_candidate(self):
        for latitude, longitude in ((95.0, 2.0), (1.0, 200.0)):
            with self.subTest(latitude=latitude, longitude=longitude):
                self.assertIsNone(
                    geocode_place_from_item(
                        {"title": "x", "position": {"lat": latitude, "lng": longitude}}
                    )
                )

    def test_non_numeric_coordinates_drop_the_candidate(self):
        for value in ("42.36", None, True, {}):
            with self.subTest(value=value):
                self.assertIsNone(
                    geocode_place_from_item({"title": "x", "position": {"lat": value, "lng": 1.0}})
                )

    def test_a_string_position_is_ignored_before_the_address_is_tried(self):
        place = geocode_place_from_item(
            {
                "title": "x",
                "position": "42.36,-71.05",
                "address": {"label": "x", "lat": 42.36, "lng": -71.05},
            }
        )

        self.assertAlmostEqual(place.latitude, 42.36, places=6)


class UnusableGeocodePayloads(SimpleTestCase):
    def test_missing_items_field_is_a_bad_payload(self):
        with self.assertRaises(Exception) as caught:
            parse_geocode_response({"results": []})

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertIn("no 'items' field", str(caught.exception))

    def test_items_must_be_a_list(self):
        with self.assertRaises(Exception):
            parse_geocode_response({"items": {"0": {}}})

    def test_no_results_at_all_is_a_place_not_found(self):
        with self.assertRaises(Exception) as caught:
            parse_geocode_response({"items": []}, query="Nowhereville")

        self.assertEqual(caught.exception.code, "PLACE_NOT_FOUND")
        self.assertEqual(caught.exception.http_status, 404)
        self.assertEqual(caught.exception.details, {"query": "Nowhereville"})

    def test_results_that_are_all_unusable_still_count_as_no_match(self):
        payload = {"items": [{"title": "Somewhere"}, {"id": "no-coordinates"}]}

        with self.assertRaises(Exception) as caught:
            parse_geocode_response(payload, query="Somewhere")

        self.assertEqual(caught.exception.code, "PLACE_NOT_FOUND")

    def test_a_non_object_item_is_reported(self):
        with self.assertRaises(Exception) as caught:
            parse_geocode_response({"items": ["Boston"]})

        self.assertIn("must be an object", str(caught.exception))

    def test_the_payload_must_be_an_object(self):
        for value in (None, [], "items", 7):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    parse_geocode_response(value)

    def test_invalid_json_body(self):
        provider, transport, _ = make_provider([json_response("<html>502</html>")])

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")

        self.assertIn("not valid JSON", str(caught.exception))
        self.assertEqual(transport.call_count, 1)


# --------------------------------------------------------------------------
# Provider behaviour
# --------------------------------------------------------------------------


class GeocodingProviderRequests(SimpleTestCase):
    def test_one_get_to_the_documented_endpoint(self):
        provider, transport, _ = make_provider([json_response(fixture())])

        provider.search_places("Faneuil Hall, Boston")

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(transport.last["url"], "https://geocode.test/v1/geocode")
        self.assertEqual(transport.last["timeout"], 3.0)
        sent = transport.last["params"]
        self.assertEqual(sent["q"], "Faneuil Hall, Boston")
        self.assertEqual(sent["limit"], "5")
        self.assertEqual(sent["apiKey"], FAKE_KEY)

    def test_explicit_limit_reaches_the_request(self):
        provider, transport, _ = make_provider([json_response(fixture())], limit=3)

        provider.search_places("Boston")

        self.assertEqual(transport.last["params"]["limit"], "3")

    def test_search_returns_every_usable_candidate(self):
        provider, _, _ = make_provider([json_response(fixture())])

        places = provider.search_places("Boston")

        self.assertEqual(len(places), 2)

    def test_geocode_asks_for_one_result_and_returns_the_best(self):
        provider, transport, _ = make_provider([json_response(fixture())])

        place = provider.geocode("Faneuil Hall")

        self.assertEqual(transport.last["params"]["limit"], "1")
        self.assertEqual(place.place_id, "here:cm:poi:12345678")

    def test_geocode_of_an_empty_answer_is_a_place_not_found(self):
        provider, _, _ = make_provider([json_response({"items": []})])

        with self.assertRaises(Exception) as caught:
            provider.geocode("Nowhereville")

        self.assertEqual(caught.exception.code, "PLACE_NOT_FOUND")

    def test_a_provider_503_with_no_json_body_is_still_unavailable(self):
        provider, transport, sleeps = make_provider(
            [json_response("<html>unavailable</html>", status=503)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston")

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertEqual(caught.exception.http_status, 502)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps, [0.5, 1.0])


class GeocodingErrorMapping(SimpleTestCase):
    def expected(self, status, payload=None):
        provider, _, _ = make_provider(
            [json_response(payload if payload is not None else {"title": "failure"}, status=status)]
            * 3
        )
        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")
        return caught.exception

    def test_upstream_bad_request_is_not_user_validation(self):
        error = self.expected(400, {"title": "Invalid query", "code": "400"})

        self.assertEqual(error.code, "PROVIDER_REQUEST_REJECTED")
        self.assertEqual(error.http_status, 502)
        self.assertIsInstance(error, ProviderRequestRejectedError)
        self.assertNotIn("validation", error.message.lower())

    def test_refused_credentials_are_not_reported_as_missing_configuration(self):
        error = self.expected(401, {"error": "unauthorized"})

        self.assertEqual(error.code, "ROUTING_PROVIDER_AUTH_FAILED")
        self.assertEqual(error.http_status, 503)
        self.assertIsInstance(error, ProviderAuthError)
        self.assertNotIsInstance(error, ProviderConfigError)
        self.assertIn("not a missing-configuration problem", error.message)

    def test_forbidden_is_also_a_refused_credential(self):
        self.assertEqual(self.expected(403).code, "ROUTING_PROVIDER_AUTH_FAILED")

    def test_provider_404_is_a_place_not_found_not_an_outage(self):
        error = self.expected(404, {"title": "Not found"})

        self.assertEqual(error.code, "PLACE_NOT_FOUND")
        self.assertEqual(error.http_status, 404)

    def test_rate_limit_is_retried_then_surfaced_with_diagnostics(self):
        provider, transport, sleeps = make_provider(
            [json_response(fixture("here_error_rate_limited.json"), status=429)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_RATE_LIMIT")
        self.assertEqual(caught.exception.http_status, 429)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(caught.exception.details["code"], "E605501")

    def test_geocoding_honours_the_same_retry_after_signal(self):
        # The throttle policy lives in the shared client, so neither adapter can
        # drift into ignoring the provider's own number.
        provider, _, sleeps = make_provider(
            [
                json_response(
                    {"title": "slow down"}, status=429, headers={"Retry-After": "3"}
                )
            ]
            * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")

        self.assertEqual(sleeps, [3.0, 3.0])
        self.assertEqual(caught.exception.details["retryAfterSeconds"], 3.0)

    def test_server_errors_are_retried_then_reported_as_unavailable(self):
        for status in (500, 502, 504):
            with self.subTest(status=status):
                error = self.expected(status)
                self.assertEqual(error.code, "ROUTING_PROVIDER_UNAVAILABLE")
                self.assertEqual(error.http_status, 502)

    def test_timeout_is_retried_then_reported(self):
        timeout = ProviderTimeoutError("the provider did not respond within 3 seconds")
        provider, transport, sleeps = make_provider([timeout, timeout, timeout])

        with self.assertRaises(ProviderTimeoutError):
            provider.search_places("Boston, MA")

        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_the_api_key_never_appears_in_an_error(self):
        provider, transport, _ = make_provider(
            [json_response({"title": "Invalid apiKey", "code": "E605"}, status=401)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")

        self.assertIn(FAKE_KEY, transport.last["params"]["apiKey"])
        blob = str(caught.exception) + json.dumps(caught.exception.details)
        self.assertNotIn(FAKE_KEY, blob)

    def test_error_payload_is_serializable_for_the_api(self):
        provider, _, _ = make_provider(
            [json_response({"title": "boom", "status": 429}, status=429)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.search_places("Boston, MA")

        self.assertEqual(
            sorted(caught.exception.to_payload()), sorted(["code", "message", "details"])
        )
        json.dumps({"error": caught.exception.to_payload()})


# --------------------------------------------------------------------------
# Handoff
# --------------------------------------------------------------------------


class PlaceToRoutingHandoff(SimpleTestCase):
    def test_a_resolved_place_becomes_a_routing_endpoint(self):
        provider, _, _ = make_provider([json_response(fixture())])
        place = provider.geocode("Faneuil Hall")

        params = build_route_params(
            LatLng(40.7128, -74.006),
            LatLng(place.latitude, place.longitude),
            datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(params["destination"], "42.3601,-71.0589")
        self.assertEqual(params["transportMode"], "truck")

    def test_labels_survive_for_the_response_payload(self):
        places = parse_geocode_response(fixture())

        for place in places:
            with self.subTest(place=place.place_id):
                self.assertTrue(place.label)
                self.assertTrue(place.provider)
                self.assertTrue(-90.0 <= place.latitude <= 90.0)
                self.assertTrue(-180.0 <= place.longitude <= 180.0)
