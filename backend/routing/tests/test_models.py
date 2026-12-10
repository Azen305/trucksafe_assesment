"""
Stage 1 model tests: persistence shape, spatial conventions and database
constraints (docs/04 4.2-4.4, docs/09 9.1 where storage is involved).

Constraint tests assert on ``IntegrityError`` on purpose: the rules must hold
even when something bypasses serializer validation (docs/04 4.4).
"""

import json
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal

from django.contrib.gis.geos import LineString, Point
from django.core.exceptions import ValidationError
from django.db import connection
from django.db import transaction
from django.db.utils import IntegrityError
from django.test import TestCase

from routing.enums import CheckpointInterval, CheckpointKind, RiskLevel, WeatherStatus
from routing.models import RouteCheckpoint, RouteOption, Trip

from .factories import (
    DEST_LAT,
    DEST_LNG,
    ORIGIN_LAT,
    ORIGIN_LNG,
    make_checkpoint,
    make_route,
    make_trip,
    sample_geometry,
)


def index_definitions(table: str) -> list[str]:
    """All index definitions Postgres reports for ``table``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = %s",
            [table],
        )
        return [row[0] for row in cursor.fetchall()]


def has_gist_index(table: str, column: str) -> bool:
    definitions = index_definitions(table)
    return any(
        "gist" in definition.lower() and f"({column})" in definition
        for definition in definitions
    )


class TripModelTests(TestCase):
    def test_uuid_primary_key_is_assigned_before_save(self) -> None:
        trip = Trip(
            origin_label="A",
            origin_point=Point(0, 0, srid=4326),
            destination_label="B",
            destination_point=Point(1, 1, srid=4326),
            departure_at=datetime.now(dt_timezone.utc),
            load_weight_lb=Decimal("1000"),
            checkpoint_interval_miles=CheckpointInterval.MILES_10,
        )
        self.assertIsNotNone(trip.id)

    def test_uuid_primary_keys_are_distinct(self) -> None:
        first = make_trip()
        second = make_trip()
        self.assertNotEqual(first.id, second.id)

    def test_points_store_longitude_first(self) -> None:
        """docs/04 4.2: ``Point(lng, lat)`` construction order."""
        trip = make_trip()
        reloaded = Trip.objects.get(pk=trip.pk)
        self.assertEqual(reloaded.origin_point.x, ORIGIN_LNG)
        self.assertEqual(reloaded.origin_point.y, ORIGIN_LAT)
        self.assertEqual(reloaded.destination_point.x, DEST_LNG)
        self.assertEqual(reloaded.destination_point.y, DEST_LAT)

    def test_points_use_srid_4326(self) -> None:
        trip = make_trip()
        reloaded = Trip.objects.get(pk=trip.pk)
        self.assertEqual(reloaded.origin_point.srid, 4326)
        self.assertEqual(reloaded.destination_point.srid, 4326)

    def test_aware_departure_time_round_trips_in_utc(self) -> None:
        """docs/02 2.6: timestamps are stored in UTC with timezone info."""
        departure = datetime(2026, 12, 10, 13, 0, tzinfo=dt_timezone.utc)
        trip = make_trip(departure_at=departure)
        reloaded = Trip.objects.get(pk=trip.pk)
        self.assertIsNotNone(reloaded.departure_at.tzinfo)
        self.assertEqual(
            reloaded.departure_at.astimezone(dt_timezone.utc),
            departure,
        )

    def test_all_documented_intervals_are_accepted(self) -> None:
        for interval in CheckpointInterval:
            trip = make_trip(checkpoint_interval_miles=interval.value)
            self.assertEqual(
                Trip.objects.get(pk=trip.pk).checkpoint_interval_miles,
                interval.value,
            )

    def test_load_weight_must_be_positive_at_database_level(self) -> None:
        for weight in (Decimal("0"), Decimal("-1")):
            with self.subTest(weight=weight):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_trip(load_weight_lb=weight)

    def test_unsupported_interval_is_rejected_at_database_level(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_trip(checkpoint_interval_miles=15)

    def test_unsupported_interval_is_rejected_by_validation(self) -> None:
        trip = Trip(
            origin_label="A",
            origin_point=Point(0, 0, srid=4326),
            destination_label="B",
            destination_point=Point(1, 1, srid=4326),
            departure_at=datetime.now(dt_timezone.utc),
            load_weight_lb=Decimal("1000"),
            checkpoint_interval_miles=15,
        )
        with self.assertRaises(ValidationError):
            trip.full_clean()

    def test_spatial_indexes_exist(self) -> None:
        """docs/04 4.4: spatial fields are indexed."""
        self.assertTrue(has_gist_index("routing_trip", "origin_point"))
        self.assertTrue(has_gist_index("routing_trip", "destination_point"))


class RouteOptionModelTests(TestCase):
    def test_new_route_defaults_are_unscored(self) -> None:
        route = make_route()
        self.assertFalse(route.is_recommended)
        self.assertFalse(route.contains_no_travel)
        self.assertFalse(route.weather_data_complete)
        self.assertIsNone(route.average_risk_score)
        self.assertIsNone(route.ranking_position)
        self.assertEqual(route.severe_miles, Decimal("0"))
        self.assertEqual(route.high_miles, Decimal("0"))
        self.assertEqual(route.no_travel_miles, Decimal("0"))
        self.assertEqual(route.unknown_miles, Decimal("0"))

    def test_geometry_round_trips_as_linestring(self) -> None:
        route = make_route()
        reloaded = RouteOption.objects.get(pk=route.pk)
        self.assertIsInstance(reloaded.geometry, LineString)
        self.assertEqual(reloaded.geometry.srid, 4326)
        self.assertEqual(len(reloaded.geometry), 4)

    def test_geojson_coordinates_are_longitude_first(self) -> None:
        """docs/04 4.2 / docs/05 5.5: GeoJSON uses ``[lng, lat]``."""
        geojson = json.loads(sample_geometry().geojson)
        self.assertEqual(geojson["type"], "LineString")
        self.assertEqual(
            geojson["coordinates"][0],
            [ORIGIN_LNG, ORIGIN_LAT],
        )

    def test_route_index_is_unique_per_trip(self) -> None:
        trip = make_trip()
        make_route(trip=trip, route_index=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_route(trip=trip, route_index=1)

    def test_same_route_index_is_allowed_for_different_trips(self) -> None:
        make_route(trip=make_trip(), route_index=1)
        make_route(trip=make_trip(), route_index=1)
        self.assertEqual(RouteOption.objects.count(), 2)

    def test_distance_must_be_positive_at_database_level(self) -> None:
        for distance in (Decimal("0"), Decimal("-0.5")):
            with self.subTest(distance=distance):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_route(distance_miles=distance)

    def test_duration_must_be_positive_at_database_level(self) -> None:
        for duration in (0, -60):
            with self.subTest(duration=duration):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_route(duration_seconds=duration)

    def test_route_index_must_be_positive_at_database_level(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_route(route_index=0)

    def test_risk_mile_fields_are_non_negative_at_database_level(self) -> None:
        for field in ("severe_miles", "high_miles", "no_travel_miles", "unknown_miles"):
            with self.subTest(field=field):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_route(**{field: Decimal("-0.001")})

    def test_average_risk_score_is_non_negative_or_null(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_route(average_risk_score=Decimal("-0.0001"))

        route = make_route(route_index=2, average_risk_score=None)
        self.assertIsNone(route.average_risk_score)

    def test_risk_category_miles_do_not_double_count(self) -> None:
        """docs/07 7.6: a segment lands in exactly one category."""
        route = make_route(
            distance_miles=Decimal("100.000"),
            severe_miles=Decimal("10.000"),
            high_miles=Decimal("20.000"),
            no_travel_miles=Decimal("5.000"),
            unknown_miles=Decimal("2.500"),
        )
        annotated = (
            RouteOption.objects.filter(pk=route.pk)
            .annotate(attributed=route.risk_category_miles)
            .first()
        )
        self.assertEqual(
            annotated.attributed,
            Decimal("37.500"),
        )
        self.assertLessEqual(annotated.attributed, annotated.distance_miles)

    def test_routes_are_ordered_by_provider_index_within_a_trip(self) -> None:
        trip = make_trip()
        make_route(trip=trip, route_index=3)
        make_route(trip=trip, route_index=1)
        make_route(trip=trip, route_index=2)
        indexes = list(
            RouteOption.objects.filter(trip=trip).values_list("route_index", flat=True)
        )
        self.assertEqual(indexes, [1, 2, 3])

    def test_spatial_index_exists_on_geometry(self) -> None:
        self.assertTrue(has_gist_index("routing_routeoption", "geometry"))


class RouteCheckpointModelTests(TestCase):
    def test_new_checkpoint_is_unknown_not_low(self) -> None:
        """docs/10 10.4: missing weather must never read as low risk."""
        checkpoint = make_checkpoint(make_route())
        self.assertEqual(checkpoint.combined_risk_level, RiskLevel.UNKNOWN)
        self.assertEqual(checkpoint.weather_status, WeatherStatus.UNAVAILABLE)

    def test_sequence_is_unique_per_route(self) -> None:
        route = make_route()
        make_checkpoint(route, sequence=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_checkpoint(route, sequence=1)

    def test_same_sequence_is_allowed_on_different_routes(self) -> None:
        trip = make_trip()
        make_checkpoint(make_route(trip=trip, route_index=1), sequence=1)
        make_checkpoint(make_route(trip=trip, route_index=2), sequence=1)
        self.assertEqual(RouteCheckpoint.objects.count(), 2)

    def test_distance_from_origin_may_be_zero_for_the_origin_sample(self) -> None:
        checkpoint = make_checkpoint(
            make_route(),
            sequence=0,
            kind=CheckpointKind.ORIGIN,
            distance_from_origin_miles=Decimal("0"),
        )
        self.assertEqual(checkpoint.distance_from_origin_miles, Decimal("0"))

    def test_negative_distance_is_rejected_at_database_level(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_checkpoint(make_route(), distance_from_origin_miles=Decimal("-1"))

    def test_origin_sample_is_not_counted_as_an_interval_checkpoint(self) -> None:
        """docs/06 6.2: the origin sample must not be a full interval."""
        route = make_route()
        origin = make_checkpoint(route, sequence=0, kind=CheckpointKind.ORIGIN)
        interval = make_checkpoint(route, sequence=1, kind=CheckpointKind.INTERVAL)
        endpoint = make_checkpoint(
            route,
            sequence=2,
            kind=CheckpointKind.DESTINATION,
            distance_from_origin_miles=Decimal("215.400"),
        )
        self.assertFalse(origin.is_counted_as_interval_checkpoint)
        self.assertTrue(interval.is_counted_as_interval_checkpoint)
        self.assertTrue(endpoint.is_counted_as_interval_checkpoint)

    def test_checkpoints_are_ordered_by_sequence(self) -> None:
        route = make_route()
        make_checkpoint(route, sequence=2, distance_from_origin_miles=Decimal("20"))
        make_checkpoint(route, sequence=1, distance_from_origin_miles=Decimal("10"))
        sequences = list(route.checkpoints.values_list("sequence", flat=True))
        self.assertEqual(sequences, [1, 2])

    def test_spatial_index_exists_on_point(self) -> None:
        self.assertTrue(has_gist_index("routing_routecheckpoint", "point"))

    def test_deleting_a_trip_removes_routes_and_checkpoints(self) -> None:
        trip = make_trip()
        route = make_route(trip=trip)
        make_checkpoint(route)
        trip.delete()
        self.assertFalse(RouteOption.objects.filter(pk=route.pk).exists())
        self.assertFalse(RouteCheckpoint.objects.exists())


class EnumTests(TestCase):
    def test_allowed_checkpoint_intervals_are_ten_twenty_fifty(self) -> None:
        self.assertEqual(
            [choice.value for choice in CheckpointInterval],
            [10, 25, 50],
        )

    def test_risk_levels_include_unknown_and_no_travel(self) -> None:
        self.assertEqual(
            {choice.value for choice in RiskLevel},
            {"low", "moderate", "high", "severe", "no_travel", "unknown"},
        )
