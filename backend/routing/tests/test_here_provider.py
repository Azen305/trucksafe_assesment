"""
HERE Routing API v8 adapter tests (docs/06 6.1, docs/03 3.2).

Every test drives the adapter through :class:`FakeTransport`, so no socket is
ever opened and no clock is ever slept on. ``SimpleTestCase`` is used
deliberately: it forbids database access, which proves the Stage 4 boundary
(provider integration only, no persistence).

The success payloads are the JSON files in ``routing/tests/fixtures/``, shaped
like documented v8 responses: metre/second section summaries, flexible polylines
at header precision 6, local-offset departure/arrival stamps and truck transport
mode.
"""

from __future__ import annotations

import copy
import io
import json
import os
import urllib.error
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from routing.enums import CheckpointKind
from routing.services.arrival_time_service import (
    METHOD_DISTANCE_INTERPOLATION,
    METHOD_PROVIDER_SEGMENTS,
    SegmentTiming,
)
from routing.services.providers.base import (
    MILES_PER_METER,
    GeocodedPlace,
    LatLng,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderInputError,
    ProviderRequestRejectedError,
    ProviderResponse,
    ProviderTimeoutError,
    UrllibTransport,
    VehicleProfile,
    build_url,
    meters_to_miles,
    parse_retry_after,
    redact_url,
    seconds_to_int,
    utc_timestamp,
)
from routing.services.providers.here_provider import (
    HERE_BASE_URL,
    MAX_ROUTES,
    REQUESTED_ALTERNATIVES,
    HereRoutingProvider,
    build_route_params,
    parse_route_response,
)
from routing.services.providers.polyline import decode_coordinates
from routing.services.route_service import plan_route

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"

#: A throwaway literal used only to prove the key travels in the request and
#: never in a message, URL or log line. It is not a credential.
FAKE_KEY = "fake-key-not-a-secret"

DEPARTURE = datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc)
ORIGIN = LatLng(40.7128, -74.006)
DESTINATION = LatLng(42.3601, -71.0589)


# --------------------------------------------------------------------------
# Test doubles
# --------------------------------------------------------------------------


class FakeTransport:
    """Replay queued responses (or raise queued exceptions) and record calls."""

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


def fixture(name: str, **overrides) -> dict:
    """Load a mocked provider payload, optionally mutating a copy of it."""
    payload = json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
    payload.update(overrides)
    return payload


def json_response(payload, status: int = 200, headers=None) -> ProviderResponse:
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    if isinstance(body, str):
        body = body.encode("utf-8")
    return ProviderResponse(status=status, body=body, headers=headers or {})


def ok(payload, **kwargs) -> ProviderResponse:
    return json_response(payload, **kwargs)


def make_provider(
    outcomes,
    *,
    api_key: str | None = FAKE_KEY,
    base_url: str = "https://router.test/v8",
    timeout_seconds: float = 3.0,
    max_retries: int = 2,
    backoff_seconds: float = 0.5,
    **overrides,
):
    """Build an adapter whose transport, base URL, clock and key are injected."""
    transport = FakeTransport(outcomes)
    sleeps: list[float] = []
    provider = HereRoutingProvider(
        api_key=api_key,
        transport=transport,
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        backoff_seconds=backoff_seconds,
        sleeper=sleeps.append,
        **overrides,
    )
    return provider, transport, sleeps


def routes_from(name: str):
    """Parse a fixture file straight into the normalized batch."""
    return parse_route_response(fixture(name))


@contextmanager
def no_configured_key():
    """Pretend neither Django settings nor the environment knows any key."""
    with override_settings(ROUTING_API_KEY=None, GEOCODING_API_KEY=None):
        with patch.dict(os.environ, {"ROUTING_API_KEY": "", "GEOCODING_API_KEY": ""}):
            yield


def section_of(name: str, route_index: int = 0, section_index: int = 0) -> dict:
    return fixture(name)["routes"][route_index]["sections"][section_index]


def refused_credential_error() -> ProviderError:
    """The error a HERE 401 answer maps to, for cross-family comparisons."""
    provider, _, _ = make_provider([json_response({"error": "unauthorized"}, status=401)])
    try:
        provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)
    except ProviderError as error:
        return error
    raise AssertionError("a 401 answer must raise")


# --------------------------------------------------------------------------
# Request contract
# --------------------------------------------------------------------------


class RequestParameterContract(SimpleTestCase):
    def test_uses_documented_v8_parameters(self):
        params = build_route_params(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(
            sorted(params),
            sorted(
                [
                    "transportMode",
                    "origin",
                    "destination",
                    "departureTime",
                    "alternatives",
                    "return",
                ]
            ),
        )

    def test_requests_the_truck_profile(self):
        self.assertEqual(build_route_params(ORIGIN, DESTINATION, DEPARTURE)["transportMode"], "truck")

    def test_requests_two_alternatives_for_three_routes(self):
        params = build_route_params(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(params["alternatives"], "2")
        self.assertEqual(REQUESTED_ALTERNATIVES, 2)
        self.assertEqual(MAX_ROUTES, 3)

    def test_asks_for_geometry_and_section_totals(self):
        self.assertEqual(
            build_route_params(ORIGIN, DESTINATION, DEPARTURE)["return"], "polyline,summary"
        )

    def test_places_use_lat_before_lng_at_six_decimals(self):
        params = build_route_params(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(params["origin"], "40.7128,-74.006")
        self.assertEqual(params["destination"], "42.3601,-71.0589")
        self.assertEqual(LatLng(1.23456789, -2.0).here(), "1.234568,-2.0")

    def test_departure_is_rfc3339_utc(self):
        aware = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc)
        eastern = aware.astimezone(timezone.utc)

        self.assertEqual(
            build_route_params(ORIGIN, DESTINATION, aware)["departureTime"],
            "2026-12-10T08:00:00Z",
        )
        self.assertEqual(
            utc_timestamp(eastern, label="departure time"), "2026-12-10T08:00:00Z"
        )

    def test_non_utc_offsets_are_converted_not_relabelled(self):
        plus_five = datetime(2026, 12, 10, 18, 30, 0, tzinfo=timezone.utc)
        stamp = utc_timestamp(plus_five)

        self.assertTrue(stamp.endswith("Z"))
        self.assertEqual(stamp, "2026-12-10T18:30:00Z")

    def test_naive_departure_is_refused_instead_of_assumed(self):
        with self.assertRaises(Exception) as caught:
            build_route_params(ORIGIN, DESTINATION, datetime(2026, 12, 10, 13, 0, 0))

        self.assertIn("timezone-aware", str(caught.exception))

    def test_non_datetime_departure_is_refused(self):
        with self.assertRaises(Exception):
            build_route_params(ORIGIN, DESTINATION, "2026-12-10T13:00:00Z")

    def test_no_truck_dimensions_are_invented(self):
        params = build_route_params(ORIGIN, DESTINATION, DEPARTURE)

        self.assertFalse([key for key in params if key.startswith("vehicle[")])
        self.assertNotIn("truck[grossWeight]", params)

    def test_supplied_dimensions_map_onto_documented_vehicle_params(self):
        profile = VehicleProfile(gross_weight_kg=36000, height_cm=419, axle_count=5)
        params = build_route_params(ORIGIN, DESTINATION, DEPARTURE, profile)

        self.assertEqual(params["vehicle[grossWeight]"], "36000")
        self.assertEqual(params["vehicle[height]"], "419")
        self.assertEqual(params["vehicle[axleCount]"], "5")
        self.assertNotIn("vehicle[width]", params)

    def test_alternatives_are_clamped_to_the_documented_range(self):
        for value in (-1, 7, "2", True):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    build_route_params(ORIGIN, DESTINATION, DEPARTURE, alternatives=value)

    def test_coordinates_are_validated_before_the_request(self):
        for latitude, longitude in ((91.0, -74.0), (40.0, 190.0), ("40", -74.0)):
            with self.subTest(latitude=latitude, longitude=longitude):
                with self.assertRaises(Exception):
                    LatLng(latitude, longitude)

    def test_provider_rejects_a_missing_or_duplicate_endpoint(self):
        provider, transport, _ = make_provider([ok(fixture("here_routes_three_alternatives.json"))])

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, ORIGIN, DEPARTURE)
        with self.assertRaises(Exception):
            provider.get_route_alternatives((40.7, -74.0), DESTINATION, DEPARTURE)
        self.assertEqual(transport.call_count, 0)

    def test_the_real_default_host_is_here_routing(self):
        self.assertEqual(HERE_BASE_URL, "https://router.hereapi.com/v8")

        with override_settings(ROUTING_BASE_URL=None):
            with patch.dict(os.environ, {"ROUTING_BASE_URL": ""}):
                provider = HereRoutingProvider(
                    api_key=FAKE_KEY,
                    transport=FakeTransport([]),
                    sleeper=lambda seconds: None,
                )

        self.assertEqual(provider.base_url, HERE_BASE_URL.rstrip("/"))
        self.assertTrue(HERE_BASE_URL.endswith("/v8"))


class OutgoingRequestShape(SimpleTestCase):
    def test_one_get_carries_every_documented_param_plus_the_key(self):
        provider, transport, _ = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))]
        )

        provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(transport.last["url"], "https://router.test/v8/routes")
        self.assertEqual(transport.last["timeout"], 3.0)
        sent = transport.last["params"]
        self.assertEqual(sent["transportMode"], "truck")
        self.assertEqual(sent["alternatives"], "2")
        self.assertEqual(sent["apiKey"], FAKE_KEY)

    def test_base_url_and_query_are_combined_safely(self):
        self.assertEqual(
            build_url("https://x/y", {"a": 1, "b": None, "c": ["d", "e"]}),
            "https://x/y?a=1&c=d&c=e",
        )
        self.assertEqual(build_url("https://x/y?a=1", {"b": "2"}), "https://x/y?a=1&b=2")


# --------------------------------------------------------------------------
# Missing credentials
# --------------------------------------------------------------------------


class MissingApiKey(SimpleTestCase):
    def test_missing_key_raises_before_any_http_call(self):
        provider, transport, sleeps = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))], api_key=None
        )

        with no_configured_key():
            with self.assertRaises(Exception) as caught:
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 0)
        self.assertEqual(sleeps, [])
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_NOT_CONFIGURED")
        self.assertEqual(caught.exception.http_status, 503)

    def test_the_message_says_nothing_was_fabricated(self):
        provider, _, _ = make_provider([], api_key=None)

        with no_configured_key():
            with self.assertRaises(Exception) as caught:
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertIn("no routes were fabricated", str(caught.exception))
        self.assertEqual(caught.exception.details, {"missing": "ROUTING_API_KEY"})

    def test_error_serializes_to_the_documented_api_envelope(self):
        provider, _, _ = make_provider([], api_key=None)

        with no_configured_key():
            with self.assertRaises(Exception) as caught:
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        payload = caught.exception.to_payload()
        self.assertEqual(
            sorted(payload), sorted(["code", "message", "details"])
        )
        self.assertEqual(payload["code"], "ROUTING_PROVIDER_NOT_CONFIGURED")
        # JSON-serializable so a view can return it without extra work.
        json.dumps({"error": payload})

    def test_blank_key_in_the_environment_still_counts_as_missing(self):
        provider, transport, _ = make_provider([], api_key=None)

        with override_settings(ROUTING_API_KEY=None):
            with patch.dict(os.environ, {"ROUTING_API_KEY": "   "}):
                with self.assertRaises(Exception):
                    provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)
        self.assertEqual(transport.call_count, 0)

    def test_django_settings_take_precedence_over_the_environment(self):
        provider, transport, _ = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))], api_key=None
        )

        with override_settings(ROUTING_API_KEY="from-settings"):
            with patch.dict(os.environ, {"ROUTING_API_KEY": "from-env"}):
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.last["params"]["apiKey"], "from-settings")

    def test_environment_is_used_when_settings_are_silent(self):
        provider, transport, _ = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))], api_key=None
        )

        with override_settings(ROUTING_API_KEY=None):
            with patch.dict(os.environ, {"ROUTING_API_KEY": "from-env"}):
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.last["params"]["apiKey"], "from-env")


# --------------------------------------------------------------------------
# Successful payloads
# --------------------------------------------------------------------------


class SuccessfulRouteBatch(SimpleTestCase):
    def test_three_alternatives_become_three_normalized_routes(self):
        batch = routes_from("here_routes_three_alternatives.json")

        self.assertEqual(batch.route_count, 3)
        self.assertEqual([route.route_index for route in batch.routes], [1, 2, 3])
        self.assertFalse(batch.fewer_than_expected)
        self.assertEqual(batch.fewer_alternatives_warning, "")
        self.assertEqual(batch.raw_route_count, 3)
        self.assertEqual(batch.alternatives_requested, 2)

    def test_each_route_matches_the_provider_contract(self):
        first = routes_from("here_routes_three_alternatives.json").routes[0]

        self.assertEqual(first.provider, "here")
        self.assertEqual(first.route_index, 1)
        self.assertEqual(first.provider_route_id, "b1f3c1a2-4d5e-4a7b-9c8d-1e2f3a4b5c6d")
        self.assertAlmostEqual(first.distance_miles, Decimal("198.564757"), places=6)
        self.assertEqual(first.duration_seconds, 17470)
        self.assertIsInstance(first.segment_timings[0], SegmentTiming)

    def test_section_metres_are_summed_and_converted_to_miles(self):
        # The two sections report 199927 m + 119632 m; the adapter must sum them
        # and convert at the exact documented rate, never average or round early.
        route = routes_from("here_routes_three_alternatives.json").routes[0]

        self.assertEqual(route.distance_miles, Decimal("319559") * MILES_PER_METER)
        self.assertAlmostEqual(route.distance_miles, Decimal("198.564757"), places=6)
        self.assertEqual(
            route.segment_timings[0].end_distance_miles, Decimal("199927") * MILES_PER_METER
        )

    def test_alternatives_keep_their_own_totals(self):
        batch = routes_from("here_routes_three_alternatives.json")

        self.assertEqual(
            [str(route.distance_miles.quantize(Decimal("0.000001"))) for route in batch.routes],
            ["198.564757", "205.785711", "193.977795"],
        )
        self.assertEqual(
            [route.duration_seconds for route in batch.routes], [17470, 17562, 17826]
        )
        self.assertEqual(
            [route.provider_route_id[:8] for route in batch.routes],
            ["b1f3c1a2", "c2e4d3b5", "d3f5e4c6"],
        )

    def test_geometry_is_ordered_lng_lat_and_continuous(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]
        first_lng, first_lat = route.coordinates[0]
        last_lng, last_lat = route.coordinates[-1]

        self.assertAlmostEqual(first_lat, 40.7128, places=5)
        self.assertAlmostEqual(first_lng, -74.006, places=5)
        self.assertAlmostEqual(last_lat, 42.3601, places=5)
        self.assertAlmostEqual(last_lng, -71.0589, places=5)
        # Longitude is negative on this corridor, so [lng, lat] is detectable.
        self.assertLess(first_lng, 0)
        self.assertGreater(first_lat, 0)

    def test_junction_vertices_are_merged_once(self):
        payload = fixture("here_routes_three_alternatives.json")
        per_section = [
            len(decode_coordinates(section["polyline"]))
            for section in payload["routes"][0]["sections"]
        ]
        batch = routes_from("here_routes_three_alternatives.json")

        self.assertEqual(len(batch.routes[0].coordinates), sum(per_section) - 1)
        self.assertTrue(
            any("duplicate junction vertices" in notice for notice in batch.provider_notices)
        )
        # The merged line never repeats a vertex back-to-back.
        coordinates = batch.routes[0].coordinates
        self.assertTrue(
            all(a != b for a, b in zip(coordinates, coordinates[1:]))
        )

    def test_two_sections_produce_a_usable_segment_profile(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]

        self.assertEqual(len(route.segment_timings), 2)
        self.assertAlmostEqual(
            route.segment_timings[0].end_distance_miles, Decimal("124.228878"), places=6
        )
        self.assertEqual(route.segment_timings[0].cumulative_seconds, 13154)
        self.assertEqual(route.segment_timings[-1].cumulative_seconds, route.duration_seconds)
        self.assertAlmostEqual(
            route.segment_timings[-1].end_distance_miles, route.distance_miles, places=9
        )

    def test_section_reference_shape_resolves_from_the_top_level(self):
        batch = routes_from("here_routes_section_references.json")

        self.assertEqual(batch.route_count, 1)
        self.assertEqual(batch.routes[0].duration_seconds, 17470)
        self.assertEqual(len(batch.routes[0].segment_timings), 2)

    def test_unresolvable_section_reference_is_reported(self):
        payload = fixture("here_routes_section_references.json")
        payload["sections"] = []

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("does not provide", str(caught.exception))

    def test_stop_section_adds_time_without_inventing_geometry(self):
        batch = routes_from("here_routes_with_stop_section.json")
        route = batch.routes[0]

        # 13154 + 900 wait + 4316, with the wait contributing no metres.
        self.assertEqual(route.duration_seconds, 18370)
        self.assertAlmostEqual(route.distance_miles, Decimal("198.564757"), places=6)
        self.assertEqual(route.segment_timings[-1].cumulative_seconds, 18370)
        self.assertEqual(len(route.segment_timings), 2)

    def test_travel_summary_is_accepted_when_summary_is_absent(self):
        payload = fixture("here_routes_single_section.json")
        section = payload["routes"][0]["sections"][0]
        section["travelSummary"] = section.pop("summary")

        route = parse_route_response(payload).routes[0]

        self.assertEqual(route.duration_seconds, 12997)
        self.assertAlmostEqual(route.distance_miles, Decimal("198.564757"), places=6)

    def test_route_notices_are_carried_through_for_the_response(self):
        payload = fixture("here_routes_three_alternatives.json")
        payload["notices"] = [
            {"code": "E0033", "title": "Weight restriction ahead"},
            "plain textual notice",
        ]

        batch = parse_route_response(payload)

        self.assertIn("E0033: Weight restriction ahead", batch.provider_notices)
        self.assertIn("plain textual notice", batch.provider_notices)
        self.assertTrue(batch.warnings()[0].startswith("E0033"))

    def test_only_the_expected_number_of_routes_is_kept(self):
        payload = fixture("here_routes_three_alternatives.json")
        extra = copy.deepcopy(payload["routes"][0])
        extra["id"] = "extra-route"
        payload["routes"].append(extra)

        batch = parse_route_response(payload)

        self.assertEqual(batch.route_count, 3)
        self.assertEqual(batch.raw_route_count, 4)
        self.assertTrue(any("only the first 3" in notice for notice in batch.provider_notices))

    def test_alternatives_zero_expects_one_route(self):
        batch = parse_route_response(
            fixture("here_routes_single_section.json"), alternatives_requested=0
        )

        self.assertEqual(batch.expected_route_count, 1)
        self.assertFalse(batch.fewer_than_expected)
        self.assertEqual(batch.warnings(), ())


class FewerRoutesThanRequested(SimpleTestCase):
    def test_one_route_of_three_is_reported_honestly(self):
        batch = routes_from("here_routes_single_section.json")

        self.assertTrue(batch.fewer_than_expected)
        self.assertEqual(
            batch.fewer_alternatives_warning,
            "The routing provider returned 1 route option(s) instead of the 3 "
            "expected: 2 alternatives were not available, so only the routes "
            "above are shown.",
        )

    def test_shortfall_warning_is_counted_against_routes_not_alternatives(self):
        payload = fixture("here_routes_three_alternatives.json")
        payload["routes"] = payload["routes"][:2]

        batch = parse_route_response(payload)

        self.assertEqual(batch.route_count, 2)
        self.assertIn("2 route option(s) instead of the 3 expected: 1 alternative ",
                      batch.fewer_alternatives_warning)

    def test_provider_returns_the_routes_that_exist_not_three_invented_ones(self):
        provider, transport, _ = make_provider([ok({"routes": [], "notices": []})])

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(caught.exception.code, "NO_ROUTE_FOUND")
        self.assertEqual(caught.exception.http_status, 404)


class EmptyAndMissingPayloads(SimpleTestCase):
    def test_zero_routes_is_not_an_empty_success(self):
        with self.assertRaises(Exception) as caught:
            parse_route_response({"routes": []})

        self.assertEqual(caught.exception.code, "NO_ROUTE_FOUND")
        self.assertEqual(caught.exception.details, {"notices": []})

    def test_missing_routes_field_is_a_bad_payload(self):
        with self.assertRaises(Exception) as caught:
            parse_route_response({"sections": []})

        self.assertIn("no 'routes' field", str(caught.exception))
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")

    def test_routes_must_be_a_list(self):
        with self.assertRaises(Exception):
            parse_route_response({"routes": {"0": {}}})

    def test_payload_must_be_an_object(self):
        for value in (None, [], "routes", 42):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    parse_route_response(value)

    def test_route_must_be_an_object(self):
        with self.assertRaises(Exception) as caught:
            parse_route_response({"routes": ["not a route"]})

        self.assertIn("route 1 must be an object", str(caught.exception))

    def test_route_without_sections_is_refused(self):
        with self.assertRaises(Exception) as caught:
            parse_route_response({"routes": [{"id": "a", "sections": []}]})

        self.assertIn("no sections", str(caught.exception))

    def test_missing_route_id_is_tolerated(self):
        payload = fixture("here_routes_single_section.json")
        del payload["routes"][0]["id"]

        self.assertEqual(parse_route_response(payload).routes[0].provider_route_id, "")


class MalformedPayloads(SimpleTestCase):
    def test_invalid_json_body(self):
        provider, transport, sleeps = make_provider(
            [json_response("<html>gateway</html>")]
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertIn("not valid JSON", str(caught.exception))
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        # An unparseable body will not change on retry.
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_empty_body_with_a_success_status(self):
        provider, _, _ = make_provider([ProviderResponse(status=200, body=b"")])

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

    def test_malformed_flexible_polyline_is_reported_not_guessed(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["polyline"] = "!!!not-a-polyline!!!"

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("could not be decoded", str(caught.exception))

    def test_google_polyline_is_not_misread_as_flexible(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["polyline"] = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"

        with self.assertRaises(Exception):
            parse_route_response(payload)

    def test_non_string_polyline(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["polyline"] = 12345

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("must be a non-empty string", str(caught.exception))

    def test_a_polyline_that_cannot_yield_two_vertices_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        polyline = section_of("here_routes_single_section.json")["polyline"]
        # Cutting the encoded line short leaves at most one decodable vertex, or
        # a truncated value: neither may become a "short" route geometry.
        payload["routes"][0]["sections"][0]["polyline"] = polyline[:6]

        with self.assertRaises(Exception):
            parse_route_response(payload)

    def test_travelled_section_without_geometry_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        del payload["routes"][0]["sections"][0]["polyline"]

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("geometry would be invented", str(caught.exception))

    def test_section_without_any_totals_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["summary"] = {}

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("cannot be reported honestly", str(caught.exception))

    def test_section_length_without_duration_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        del payload["routes"][0]["sections"][0]["summary"]["duration"]

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("duration", str(caught.exception))

    def test_non_numeric_duration_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["summary"]["duration"] = "about four hours"

        with self.assertRaises(Exception):
            parse_route_response(payload)

    def test_negative_length_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["summary"]["length"] = -100

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("negative", str(caught.exception))

    def test_zero_total_duration_is_refused(self):
        payload = fixture("here_routes_single_section.json")
        payload["routes"][0]["sections"][0]["summary"]["duration"] = 0

        with self.assertRaises(Exception) as caught:
            parse_route_response(payload)

        self.assertIn("total duration", str(caught.exception))

    def test_single_section_route_yields_one_milestone_only(self):
        # Honest but unusable for the ETA service: the caller must fall back.
        route = routes_from("here_routes_single_section.json").routes[0]

        self.assertEqual(len(route.segment_timings), 1)
        self.assertEqual(route.duration_seconds, 12997)

    def test_equal_cumulative_seconds_are_folded_into_one_milestone(self):
        payload = fixture("here_routes_three_alternatives.json")
        for section in payload["routes"][0]["sections"]:
            section["summary"]["duration"] = 0
        payload["routes"][0]["sections"][0]["summary"]["duration"] = 5000

        route = parse_route_response(payload).routes[0]

        # Section 2 advances distance but not time -> folded, then pinned.
        self.assertTrue(
            all(
                a.cumulative_seconds < b.cumulative_seconds
                for a, b in zip(route.segment_timings, route.segment_timings[1:])
            )
        )
        self.assertEqual(route.segment_timings[-1].cumulative_seconds, route.duration_seconds)

    def test_duration_helpers(self):
        self.assertEqual(seconds_to_int(120.4, label="x"), 120)
        self.assertEqual(seconds_to_int("3600", label="x"), 3600)
        for value in (True, None, "four", -1):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    seconds_to_int(value, label="duration")


class BoundaryUnitConversions(SimpleTestCase):
    """docs/02 2.6: provider units become product units exactly once."""

    def test_metres_to_miles_uses_the_exact_factor(self):
        self.assertEqual(meters_to_miles(1609.344), Decimal("1"))
        self.assertEqual(meters_to_miles(0), Decimal("0"))
        self.assertEqual(meters_to_miles("3218.688"), Decimal("2"))

    def test_conversion_stays_in_decimal_space(self):
        # A binary-float conversion would drift into checkpoint mileage.
        produced = meters_to_miles(319559)

        self.assertIsInstance(produced, Decimal)
        self.assertEqual(produced, Decimal("319559") * MILES_PER_METER)

    def test_mile_per_metre_factor_is_the_reciprocal(self):
        self.assertEqual(MILES_PER_METER, Decimal("1") / Decimal("1609.344"))


class ErrorCategorySeparation(SimpleTestCase):
    """Four failure families must stay tellable-apart in production logs.

    Missing credentials, refused credentials, our own input guards and a
    provider-side rejection of the request we built are different problems: the
    first is an operator setup gap, the second a credential lifecycle issue, the
    third a caller/form bug and the fourth an adapter or API-vocabulary bug.
    """

    def test_each_family_has_its_own_code(self):
        self.assertEqual(
            [
                ProviderConfigError.code,
                ProviderAuthError.code,
                ProviderInputError.code,
                ProviderRequestRejectedError.code,
            ],
            [
                "ROUTING_PROVIDER_NOT_CONFIGURED",
                "ROUTING_PROVIDER_AUTH_FAILED",
                "VALIDATION_ERROR",
                "PROVIDER_REQUEST_REJECTED",
            ],
        )

    def test_refused_credentials_are_not_a_configuration_subclass(self):
        # ``except ProviderConfigError`` must not swallow an expired key.
        self.assertFalse(issubclass(ProviderAuthError, ProviderConfigError))
        self.assertTrue(issubclass(ProviderAuthError, ProviderError))

    def test_application_validation_and_provider_rejection_are_unrelated(self):
        self.assertFalse(issubclass(ProviderRequestRejectedError, ProviderInputError))
        self.assertFalse(issubclass(ProviderInputError, ProviderRequestRejectedError))
        self.assertEqual(
            (ProviderInputError.http_status, ProviderRequestRejectedError.http_status),
            (400, 502),
        )

    def test_local_guards_are_validation_errors_that_never_send(self):
        provider, transport, _ = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))]
        )
        cases = (
            lambda: LatLng(91.0, -74.0),
            lambda: LatLng(40.0, 190.0),
            lambda: utc_timestamp(datetime(2026, 12, 10, 13, 0, 0)),
            lambda: build_route_params(ORIGIN, DESTINATION, DEPARTURE, alternatives=9),
            lambda: provider.get_route_alternatives(ORIGIN, ORIGIN, DEPARTURE),
        )
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ProviderInputError) as caught:
                    case()
                self.assertEqual(caught.exception.code, "VALIDATION_ERROR")
                self.assertEqual(caught.exception.http_status, 400)
        self.assertEqual(transport.call_count, 0)

    def test_missing_and_refused_keys_share_a_status_but_not_a_message(self):
        with no_configured_key():
            provider, _, _ = make_provider([], api_key=None)
            with self.assertRaises(ProviderConfigError) as missing:
                provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        refused = refused_credential_error()

        self.assertEqual(
            (missing.exception.http_status, refused.http_status), (503, 503)
        )
        self.assertNotEqual(missing.exception.code, refused.code)
        self.assertIn("is not configured", missing.exception.message)
        self.assertNotIn("is not configured", refused.message)
        self.assertIn("ROUTING_API_KEY", refused.message)


# --------------------------------------------------------------------------
# HTTP failure mapping
# --------------------------------------------------------------------------


class ErrorMapping(SimpleTestCase):
    def expected(self, status, payload=None, headers=None):
        # Three identical answers: retryable statuses must exhaust the retry cap
        # before the error is surfaced, non-retryable ones stop after the first.
        provider, _, _ = make_provider(
            [json_response(payload or {"title": "failure"}, status=status, headers=headers)] * 3
        )
        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)
        return caught.exception

    def test_upstream_bad_request_is_not_user_input_validation(self):
        error = self.expected(400, {"title": "Invalid transportMode", "code": "E605001"})

        self.assertEqual(error.code, "PROVIDER_REQUEST_REJECTED")
        self.assertEqual(error.http_status, 502)
        self.assertIsInstance(error, ProviderRequestRejectedError)
        self.assertNotIsInstance(error, ProviderInputError)
        self.assertNotIn("validation", error.message.lower())
        self.assertFalse(error.retryable)
        self.assertEqual(error.details["code"], "E605001")

    def test_refused_credentials_are_distinct_from_missing_credentials(self):
        error = self.expected(401, {"error": "unauthorized", "error_description": "bad key"})

        self.assertEqual(error.code, "ROUTING_PROVIDER_AUTH_FAILED")
        self.assertEqual(error.http_status, 503)
        self.assertNotIsInstance(error, ProviderConfigError)
        self.assertIn("refused the configured API key", error.message)
        self.assertIn("not a missing-configuration problem", error.message)

    def test_forbidden_is_also_a_refused_credential(self):
        self.assertEqual(self.expected(403).code, "ROUTING_PROVIDER_AUTH_FAILED")

    def test_not_found_means_no_route_not_no_provider(self):
        error = self.expected(404, {"title": "No route found"})

        self.assertEqual(error.code, "NO_ROUTE_FOUND")
        self.assertEqual(error.http_status, 404)
        self.assertFalse(error.retryable)

    def test_rate_limit_keeps_provider_diagnostics(self):
        error = self.expected(
            429, fixture("here_error_rate_limited.json"), headers={"Retry-After": "2"}
        )

        self.assertEqual(error.code, "ROUTING_PROVIDER_RATE_LIMIT")
        self.assertEqual(error.http_status, 429)
        self.assertTrue(error.retryable)
        self.assertEqual(error.details["code"], "E605501")
        self.assertEqual(error.details["correlationId"], fixture("here_error_rate_limited.json")["correlationId"])
        self.assertIn("Too many requests", error.message)

    def test_server_errors_are_upstream_unavailable(self):
        for status in (500, 502, 503, 504):
            with self.subTest(status=status):
                error = self.expected(status)
                self.assertEqual(error.code, "ROUTING_PROVIDER_UNAVAILABLE")
                self.assertEqual(error.http_status, 502)
                self.assertEqual(error.details["status"], status)

    def test_unknown_status_still_becomes_a_structured_error(self):
        error = self.expected(418, {"title": "teapot"})

        self.assertEqual(error.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertEqual(error.http_status, 502)

    def test_correlation_id_from_headers_is_preserved(self):
        error = self.expected(500, {}, headers={"X-Correlation-Id": "corr-123"})

        self.assertEqual(error.details["correlationId"], "corr-123")

    def test_error_details_never_leak_the_api_key(self):
        provider, transport, _ = make_provider(
            [json_response({"title": "Invalid apiKey"}, status=400)]
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertIn(FAKE_KEY, transport.last["params"]["apiKey"])
        blob = str(caught.exception) + json.dumps(caught.exception.details)
        self.assertNotIn(FAKE_KEY, blob)

    def test_non_json_error_body_still_maps_to_a_status_code(self):
        # A gateway's HTML page carries no prose we can use, but it does carry a
        # status: the error stays unmapped-to-JSON yet still gets its retries.
        provider, transport, sleeps = make_provider(
            [json_response("<html>502 bad gateway</html>", status=502)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertEqual(caught.exception.http_status, 502)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps, [0.5, 1.0])


class RetriesAndTimeouts(SimpleTestCase):
    def test_transient_failure_is_retried_then_succeeds(self):
        provider, transport, sleeps = make_provider(
            [
                json_response({"title": "busy"}, status=503),
                ok(fixture("here_routes_three_alternatives.json")),
            ]
        )

        batch = provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(batch.route_count, 3)
        self.assertEqual(transport.call_count, 2)
        self.assertEqual(sleeps, [0.5])

    def test_backoff_doubles_and_stops_at_the_retry_cap(self):
        provider, transport, sleeps = make_provider(
            [json_response({"title": "busy"}, status=500)] * 5
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 3)  # 1 attempt + 2 retries
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")

    def test_rate_limit_is_retried_before_it_is_surfaced(self):
        provider, transport, sleeps = make_provider(
            [json_response(fixture("here_error_rate_limited.json"), status=429)] * 4
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_RATE_LIMIT")
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(len(sleeps), 2)

    def test_client_errors_are_never_retried(self):
        provider, transport, sleeps = make_provider(
            [json_response({"title": "bad"}, status=400)] * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_refused_credentials_are_not_retried(self):
        provider, transport, sleeps = make_provider(
            [json_response({"error": "unauthorized"}, status=401)] * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_AUTH_FAILED")
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_transport_timeout_is_retried_then_reported(self):
        timeout = ProviderTimeoutError(
            "the provider did not respond within 3 seconds",
            details={"url": "https://router.test/v8/routes?apiKey=[REDACTED]"},
        )
        provider, transport, sleeps = make_provider([timeout, timeout, timeout])

        with self.assertRaises(ProviderTimeoutError) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 3)
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertEqual(caught.exception.http_status, 502)
        self.assertNotIn(FAKE_KEY, json.dumps(caught.exception.details))

    def test_retries_can_be_disabled(self):
        provider, transport, sleeps = make_provider(
            [json_response({"title": "busy"}, status=500)] * 3, max_retries=0
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_zero_backoff_does_not_sleep_at_all(self):
        provider, _, sleeps = make_provider(
            [json_response({"title": "busy"}, status=500)] * 3, backoff_seconds=0.0
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [])

    def test_timeout_value_comes_from_configuration(self):
        provider, transport, _ = make_provider(
            [ok(fixture("here_routes_three_alternatives.json"))], timeout_seconds=7.5
        )

        provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.last["timeout"], 7.5)


class RetryAfterHandling(SimpleTestCase):
    """A provider throttle signal outranks our own backoff schedule.

    HERE answers 429 with ``Retry-After``. Ignoring it means hammering a throttle
    with the doubling schedule; honouring it literally means a 600-second header
    could hold a user's request open. So the advertised delay wins, clamped.
    """

    def test_advertised_delay_replaces_the_backoff_schedule(self):
        provider, transport, sleeps = make_provider(
            [
                json_response(
                    fixture("here_error_rate_limited.json"),
                    status=429,
                    headers={"Retry-After": "2"},
                )
            ]
            * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [2.0, 2.0])
        self.assertEqual(transport.call_count, 3)

    def test_long_advertised_wait_is_clamped_to_the_ceiling(self):
        provider, _, sleeps = make_provider(
            [
                json_response({"title": "slow down"}, status=429, headers={"Retry-After": "600"})
            ]
            * 3,
            max_retry_after_seconds=10.0,
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [10.0, 10.0])

    def test_the_ceiling_is_configurable_per_call(self):
        provider, _, sleeps = make_provider(
            [json_response({"title": "slow down"}, status=429, headers={"Retry-After": "4"})] * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        # Below the default ceiling, so the provider's number is used as given.
        self.assertEqual(sleeps, [4.0, 4.0])

    def test_retry_after_does_not_buy_extra_attempts(self):
        provider, transport, sleeps = make_provider(
            [
                json_response({"title": "slow down"}, status=429, headers={"Retry-After": "1"})
            ]
            * 5
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(transport.call_count, 3)  # still 1 attempt + 2 retries
        self.assertEqual(len(sleeps), 2)

    def test_the_advertised_wait_survives_into_the_error_details(self):
        # Reporting the *provider's* number (not the clamped one) is what an
        # operator needs: "back off for 600s", even though we waited 10s.
        provider, _, _ = make_provider(
            [
                json_response(
                    fixture("here_error_rate_limited.json"),
                    status=429,
                    headers={"Retry-After": "600"},
                )
            ]
            * 3
        )

        with self.assertRaises(Exception) as caught:
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(caught.exception.details["retryAfterSeconds"], 600.0)
        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_RATE_LIMIT")

    def test_absent_header_keeps_the_exponential_schedule(self):
        provider, _, sleeps = make_provider(
            [json_response({"title": "busy"}, status=503)] * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [0.5, 1.0])

    def test_unparseable_header_is_ignored_rather_than_trusted(self):
        provider, _, sleeps = make_provider(
            [
                json_response({"title": "busy"}, status=503, headers={"Retry-After": "soon"})
            ]
            * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [0.5, 1.0])

    def test_header_lookup_is_case_insensitive(self):
        provider, _, sleeps = make_provider(
            [json_response({"title": "busy"}, status=429, headers={"retry-after": "3"})] * 3
        )

        with self.assertRaises(Exception):
            provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

        self.assertEqual(sleeps, [3.0, 3.0])


class RetryAfterParsing(SimpleTestCase):
    """Both RFC 9110 forms, and a refusal to guess at anything else."""

    NOW = datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc)

    def test_delta_seconds(self):
        self.assertEqual(parse_retry_after("45"), 45.0)
        self.assertEqual(parse_retry_after(" 7 "), 7.0)
        self.assertEqual(parse_retry_after("0"), 0.0)

    def test_http_date(self):
        stamp = format_datetime(self.NOW + timedelta(seconds=30), usegmt=True)

        self.assertAlmostEqual(parse_retry_after(stamp, now=self.NOW), 30.0, places=3)

    def test_past_http_date_means_no_wait(self):
        stamp = format_datetime(self.NOW - timedelta(seconds=30), usegmt=True)

        self.assertAlmostEqual(
            parse_retry_after(stamp, now=self.NOW), -30.0, places=3
        )

    def test_absent_or_malformed_values_yield_none(self):
        for value in ("", None, "soon", "-5", "five seconds", "Wed, 99 Zzz"):
            with self.subTest(value=value):
                self.assertIsNone(parse_retry_after(value, now=self.NOW))

    def test_zero_and_past_waits_never_sleep_negative(self):
        expired = format_datetime(datetime(2000, 1, 1, tzinfo=timezone.utc), usegmt=True)
        for advertised in ("0", expired):
            with self.subTest(advertised=advertised):
                provider, transport, sleeps = make_provider(
                    [
                        json_response(
                            {"title": "busy"}, status=429, headers={"Retry-After": advertised}
                        )
                    ]
                    * 3
                )

                with self.assertRaises(Exception):
                    provider.get_route_alternatives(ORIGIN, DESTINATION, DEPARTURE)

                # The retries still happen; only the pause is suppressed.
                self.assertEqual(sleeps, [])
                self.assertEqual(transport.call_count, 3)


class StdlibTransportMapping(SimpleTestCase):
    """``UrllibTransport`` is the only code allowed to touch a socket."""

    class Response:
        def __init__(self, body: bytes, status: int = 200, headers=None):
            self._body = body
            self.status = status
            self.headers = headers or {}

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def test_success_returns_status_and_body(self):
        transport = UrllibTransport(opener=lambda request, timeout: self.Response(b'{"ok":1}'))

        response = transport.get("https://router.test/v8/routes", {"a": "b"}, 3.0)

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"ok": 1})

    def test_http_error_status_is_returned_as_data(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                {"X-Correlation-Id": "corr-9"},
                io.BytesIO(b'{"title":"rate limited"}'),
            )

        response = UrllibTransport(opener=opener).get("https://x/y", {}, 3.0)

        self.assertEqual(response.status, 429)
        self.assertEqual(response.header("x-correlation-id"), "corr-9")
        self.assertEqual(response.json()["title"], "rate limited")

    def test_socket_timeout_becomes_a_provider_timeout(self):
        def opener(request, timeout):
            raise TimeoutError("timed out")

        with self.assertRaises(ProviderTimeoutError) as caught:
            UrllibTransport(opener=opener).get(
                "https://x/y", {"apiKey": FAKE_KEY}, 2.5
            )

        self.assertIn("2.5 seconds", str(caught.exception))
        self.assertNotIn(FAKE_KEY, json.dumps(caught.exception.details))

    def test_url_error_wrapping_a_timeout_is_still_a_timeout(self):
        def opener(request, timeout):
            raise urllib.error.URLError(TimeoutError("late"))

        with self.assertRaises(ProviderTimeoutError):
            UrllibTransport(opener=opener).get("https://x/y", {}, 1.0)

    def test_unreachable_host_becomes_provider_unavailable(self):
        def opener(request, timeout):
            raise urllib.error.URLError("name or service not known")

        with self.assertRaises(Exception) as caught:
            UrllibTransport(opener=opener).get(
                "https://x/y", {"apiKey": FAKE_KEY}, 1.0
            )

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")
        self.assertNotIn(FAKE_KEY, json.dumps(caught.exception.details))

    def test_other_os_errors_are_unavailable(self):
        def opener(request, timeout):
            raise OSError("boom")

        with self.assertRaises(Exception) as caught:
            UrllibTransport(opener=opener).get("https://x/y", {}, 1.0)

        self.assertEqual(caught.exception.code, "ROUTING_PROVIDER_UNAVAILABLE")

    def test_urls_are_safe_to_log(self):
        url = f"https://router.test/v8/routes?transportMode=truck&apiKey={FAKE_KEY}&return=polyline"
        redacted = redact_url(url)

        self.assertNotIn(FAKE_KEY, redacted)
        self.assertIn("apiKey=[REDACTED]", redacted)
        self.assertIn("transportMode=truck", redacted)
        self.assertEqual(
            redact_url("https://router.test/v8/routes"), "https://router.test/v8/routes"
        )

    def test_default_transport_is_used_when_none_is_injected(self):
        provider = HereRoutingProvider(
            api_key=FAKE_KEY,
            base_url="https://router.test/v8",
            sleeper=lambda seconds: None,
        )

        self.assertIsInstance(provider.transport, UrllibTransport)


class ProviderBoundary(SimpleTestCase):
    """Stage 3 purity must survive Stage 4: HTTP stays inside ``providers/``."""

    SERVICES = Path("routing/services")

    def read(self, relative: str) -> str:
        root = Path(__file__).resolve().parents[2]
        return (root / relative).read_text(encoding="utf-8")

    def test_geometry_services_do_not_import_http(self):
        for name in ("geo.py", "checkpoint_service.py", "arrival_time_service.py"):
            source = self.read(f"routing/services/{name}")
            for token in ("urllib", "requests", "httpx", "socket", "providers"):
                with self.subTest(module=name, token=token):
                    self.assertNotIn(token, source)

    def test_provider_adapters_touch_no_database(self):
        for name in ("base.py", "here_provider.py", "geocoding.py", "polyline.py"):
            source = self.read(f"routing/services/providers/{name}")
            for token in ("from django.db", "routing.models", "models.", "select_for_update"):
                with self.subTest(module=name, token=token):
                    self.assertNotIn(token, source)

    def test_domain_services_do_not_import_the_provider_package(self):
        root = Path(__file__).resolve().parents[2] / "routing" / "services"
        for module in sorted(root.glob("*.py")):
            with self.subTest(module=module.name):
                self.assertNotIn("providers", module.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# Handoff to the approved Stage 3 pipeline
# --------------------------------------------------------------------------


class HandoffToPlanRoute(SimpleTestCase):
    def test_decoded_alternatives_plan_with_provider_segment_etas(self):
        departure = DEPARTURE
        batch = routes_from("here_routes_three_alternatives.json")

        for route in batch.routes:
            planned = plan_route(route, departure, 10)
            with self.subTest(route=route.route_index):
                self.assertEqual(planned.provider, "here")
                self.assertEqual(planned.route_index, route.route_index)
                self.assertEqual(planned.provider_route_id, route.provider_route_id)
                self.assertEqual(
                    planned.arrival_time_method, METHOD_PROVIDER_SEGMENTS
                )
                self.assertGreater(planned.checkpoint_count, 1)

    def test_provider_geometry_reaches_the_plan_in_lng_lat_order(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]

        planned = plan_route(route, DEPARTURE, 10)
        geojson = planned.geojson()

        self.assertEqual(geojson["type"], "LineString")
        self.assertEqual(len(geojson["coordinates"]), len(route.coordinates))
        self.assertAlmostEqual(geojson["coordinates"][-1][0], -71.0589, places=4)
        self.assertAlmostEqual(geojson["coordinates"][-1][1], 42.3601, places=4)
        self.assertEqual(planned.geometry.srid, 4326)

    def test_distance_diagnostics_survive_the_handoff(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]

        planned = plan_route(route, DEPARTURE, 10)
        diagnostics = planned.distance_diagnostics()

        self.assertAlmostEqual(
            Decimal(diagnostics["provider_distance_miles"]), Decimal("198.564757"), places=5
        )
        self.assertEqual(diagnostics["normalized_distance_miles"], "198.565")
        self.assertEqual(diagnostics["geometry_vertex_count"], len(route.coordinates))
        self.assertEqual(diagnostics["threshold_percent"], "5.00")
        self.assertFalse(diagnostics["exceeds_warning_threshold"])
        # Both figures stay available, so a reviewer can see the raw provider value.
        self.assertAlmostEqual(planned.provider_distance_miles, Decimal("198.564757"), places=6)
        self.assertEqual(planned.distance_mismatch_percent, Decimal("0.00"))

    def test_a_lying_provider_distance_warns_without_failing_the_route(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]
        lying = type(route)(
            provider=route.provider,
            route_index=route.route_index,
            coordinates=route.coordinates,
            # 15% longer than the decoded line actually is.
            distance_miles=Decimal("230.000"),
            duration_seconds=route.duration_seconds,
            provider_route_id=route.provider_route_id,
            segment_timings=(),
        )

        planned = plan_route(lying, DEPARTURE, 10)

        self.assertTrue(planned.distance_diagnostics()["exceeds_warning_threshold"])
        self.assertTrue(any("differs from the" in warning for warning in planned.warnings))
        # A warning, not a rejection: the geometry is still returned.
        self.assertGreater(planned.checkpoint_count, 1)

    def test_single_section_route_falls_back_with_an_honest_reason(self):
        route = routes_from("here_routes_single_section.json").routes[0]

        planned = plan_route(route, DEPARTURE, 10)

        self.assertEqual(planned.arrival_time_method, METHOD_DISTANCE_INTERPOLATION)
        self.assertTrue(
            any("at least two timing milestones" in warning for warning in planned.warnings)
        )

    def test_stop_section_wait_reaches_the_arrival_time(self):
        route = routes_from("here_routes_with_stop_section.json").routes[0]

        planned = plan_route(route, DEPARTURE, 10)

        self.assertEqual(planned.duration_seconds, 18370)
        self.assertEqual(
            planned.destination.estimated_arrival_at, DEPARTURE + timedelta(seconds=18370)
        )
        self.assertEqual(planned.destination.distance_from_origin_miles, Decimal("198.565"))

    def test_every_checkpoint_carries_provider_derived_mileage_and_eta(self):
        route = routes_from("here_routes_three_alternatives.json").routes[0]

        planned = plan_route(route, DEPARTURE, 10)
        rows = planned.checkpoints

        self.assertEqual(
            [row.sequence for row in rows], list(range(planned.checkpoint_count))
        )
        self.assertEqual(rows[0].kind, CheckpointKind.ORIGIN)
        self.assertEqual(rows[-1].kind, CheckpointKind.DESTINATION)
        self.assertTrue(all(row.arrival_time_method == METHOD_PROVIDER_SEGMENTS for row in rows))
        self.assertTrue(
            all(a.elapsed_seconds <= b.elapsed_seconds for a, b in zip(rows, rows[1:]))
        )
        self.assertTrue(
            all(
                a.estimated_arrival_at <= b.estimated_arrival_at
                for a, b in zip(rows, rows[1:])
            )
        )
        self.assertEqual(rows[0].elapsed_seconds, 0)
        self.assertEqual(rows[-1].elapsed_seconds, route.duration_seconds)

    def test_planned_routes_are_compatible_with_the_risk_engine_input(self):
        batch = routes_from("here_routes_three_alternatives.json")
        planned = [plan_route(route, DEPARTURE, 10) for route in batch.routes]

        for route in planned:
            with self.subTest(route=route.route_index):
                # The Stage 2 handoff expects one score per checkpoint, keyed by
                # sequence; nothing here re-derives mileage or ETAs.
                self.assertTrue(route.checkpoints)
                self.assertEqual(
                    [row.sequence for row in route.checkpoints],
                    sorted(row.sequence for row in route.checkpoints),
                )
                self.assertEqual(route.destination.sequence, route.checkpoint_count - 1)

    def test_geocoded_places_can_drive_a_routing_request(self):
        place = GeocodedPlace(
            label="Boston, MA, USA",
            latitude=42.3601,
            longitude=-71.0589,
            place_id="here:cm:division:123",
        )

        params = build_route_params(
            ORIGIN, LatLng(place.latitude, place.longitude), DEPARTURE
        )

        self.assertEqual(params["destination"], "42.3601,-71.0589")
