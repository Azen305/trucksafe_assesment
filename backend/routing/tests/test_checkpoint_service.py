"""
Checkpoint generation tests (docs/06 6.2, Stage 3 acceptance criterion B).

The documented table is the contract: a 100 mile route sampled every 25 miles
produces mile 0 (origin), 25, 50, 75 and 100 (destination) with sequences 0..4.
Everything else here protects the properties the risk engine relies on: strictly
monotonic distances, no checkpoint beyond the route distance, an origin that owns
no mileage and coordinates placed by distance rather than by vertex index.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from django.contrib.gis.geos import LineString, MultiLineString
from django.test import SimpleTestCase

from risk_engine.services import evaluate_checkpoint, score_route
from routing.enums import CheckpointInterval, CheckpointKind
from routing.services import checkpoint_service
from routing.services.arrival_time_service import ArrivalTimeError
from routing.services.checkpoint_service import (
    ALLOWED_INTERVAL_MILES,
    DESTINATION_TOLERANCE_MILES,
    KIND_DESTINATION,
    KIND_INTERVAL,
    KIND_ORIGIN,
    build_checkpoints,
    checkpoints_without_risk,
    generate_checkpoints,
    interval_distances,
    to_checkpoint_scores,
    validate_interval,
)
from routing.services.geo import (
    GeometryError,
    coordinate_at_miles,
    fraction_along,
    haversine_miles,
    measure_geometry,
    quantize_miles,
)
from routing.services.route_service import (
    ProviderRoute,
    RoutePlanningError,
    plan_route,
    plan_routes,
)

SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

NYC_LAT = 40.7128
NYC_LNG = -74.0060

#: Miles per degree of longitude at NYC_LAT, measured with the formula under test
#: so the fixtures stay self-consistent instead of hard-coding a magic step.
MILES_PER_DEGREE_LNG = float(haversine_miles((NYC_LNG, NYC_LAT), (NYC_LNG + 1, NYC_LAT)))

#: A ~1 mile step, used to build deliberately uneven vertex spacing.
NEAR_ONE_MILE_DEG = 1.0 / MILES_PER_DEGREE_LNG


def straight_line(hops: int, miles_per_hop: float = 25.0) -> list[tuple[float, float]]:
    """A flat east-west line with ``hops`` equal-length segments."""
    step = miles_per_hop / MILES_PER_DEGREE_LNG
    return [(NYC_LNG + index * step, NYC_LAT) for index in range(hops + 1)]


def uneven_line() -> list[tuple[float, float]]:
    """Two ~1 mile hops followed by one ~52 mile hop.

    Index-based sampling would bunch every checkpoint inside the first two
    vertices; distance-based sampling must instead place them along the long
    final segment.
    """
    return [
        (NYC_LNG, NYC_LAT),
        (NYC_LNG + NEAR_ONE_MILE_DEG, NYC_LAT),
        (NYC_LNG + 2 * NEAR_ONE_MILE_DEG, NYC_LAT),
        (NYC_LNG + 2 * NEAR_ONE_MILE_DEG + 1.0, NYC_LAT),
    ]


def distances_of(placements) -> list[Decimal]:
    return [placement.distance_from_origin_miles for placement in placements]


def kinds_of(placements) -> list[str]:
    return [placement.kind for placement in placements]


class IntervalRuleTests(SimpleTestCase):
    """docs/04 4.4 restricts sampling to 10, 25 or 50 miles."""

    def test_documented_intervals_are_accepted(self):
        self.assertEqual(ALLOWED_INTERVAL_MILES, (10, 25, 50))
        for interval in (10, 25, 50):
            with self.subTest(interval=interval):
                self.assertEqual(validate_interval(interval), interval)

    def test_allowed_intervals_match_the_persisted_choices(self):
        self.assertEqual(
            ALLOWED_INTERVAL_MILES, tuple(int(value) for value in CheckpointInterval)
        )

    def test_anything_else_is_rejected(self):
        for bad in (0, 1, 5, 15, 20, 30, 100, -25, 25.5, True, None, "abc", "", [25]):
            with self.subTest(interval=bad):
                with self.assertRaises(ValueError):
                    validate_interval(bad)

    def test_numeric_strings_are_coerced_but_fractions_are_not(self):
        self.assertEqual(validate_interval("25"), 25)
        self.assertEqual(validate_interval(" 10 "), 10)
        with self.assertRaises(ValueError):
            validate_interval("25.0")

    def test_interval_distances_stop_before_the_route_end(self):
        self.assertEqual(
            interval_distances(Decimal("100"), 25),
            [Decimal(25), Decimal(50), Decimal(75)],
        )

    def test_interval_distances_are_empty_for_a_short_route(self):
        self.assertEqual(interval_distances(Decimal("8"), 25), [])
        # Exactly the interval is the destination's position, not a sample.
        self.assertEqual(interval_distances(Decimal("25"), 25), [])


class HundredMileRouteTests(SimpleTestCase):
    """The acceptance table: 100 miles at a 25 mile interval."""

    def setUp(self):
        self.profile = measure_geometry(straight_line(4))
        self.placements = generate_checkpoints(self.profile, Decimal("100"), 25)

    def test_expected_sequence_kind_and_distance_table(self):
        self.assertEqual(
            [
                (p.sequence, p.kind, p.distance_from_origin_miles)
                for p in self.placements
            ],
            [
                (0, KIND_ORIGIN, Decimal("0.000")),
                (1, KIND_INTERVAL, Decimal("25.000")),
                (2, KIND_INTERVAL, Decimal("50.000")),
                (3, KIND_INTERVAL, Decimal("75.000")),
                (4, KIND_DESTINATION, Decimal("100.000")),
            ],
        )

    def test_destination_is_not_duplicated_when_it_sits_on_an_interval(self):
        self.assertEqual(len(self.placements), 5)
        self.assertEqual(kinds_of(self.placements).count(KIND_DESTINATION), 1)
        self.assertEqual(
            len(distances_of(self.placements)), len(set(distances_of(self.placements)))
        )
        self.assertEqual(self.placements[-1].distance_from_origin_miles, Decimal("100.000"))

    def test_origin_owns_no_mileage_segment(self):
        origin = self.placements[0]
        self.assertTrue(origin.is_origin)
        self.assertFalse(origin.owns_segment)

    def test_every_other_checkpoint_owns_a_segment(self):
        for placement in self.placements[1:]:
            with self.subTest(sequence=placement.sequence):
                self.assertTrue(placement.owns_segment)

    def test_distances_are_strictly_monotonic(self):
        distances = distances_of(self.placements)
        self.assertEqual(distances, sorted(distances))
        for earlier, later in zip(distances, distances[1:]):
            self.assertGreater(later, earlier)

    def test_no_checkpoint_exceeds_the_route_distance(self):
        for placement in self.placements:
            self.assertLessEqual(placement.distance_from_origin_miles, Decimal("100"))

    def test_sequences_are_contiguous_from_zero(self):
        self.assertEqual(
            [p.sequence for p in self.placements], list(range(len(self.placements)))
        )

    def test_last_checkpoint_is_always_the_destination(self):
        self.assertTrue(self.placements[-1].is_destination)
        self.assertFalse(self.placements[-1].is_origin)

    def test_mileage_is_quantized_to_three_decimal_places(self):
        for placement in self.placements:
            self.assertEqual(
                placement.distance_from_origin_miles,
                placement.distance_from_origin_miles.quantize(Decimal("0.001")),
            )

    def test_endpoints_sit_on_the_provider_line(self):
        # The origin and destination checkpoints reuse the delivered vertices
        # exactly, so a route never drifts off its own ends.
        self.assertEqual(
            (self.placements[0].longitude, self.placements[0].latitude),
            self.profile.coordinates[0],
        )
        self.assertEqual(
            self.placements[-1].coordinate, self.profile.coordinates[-1]
        )

    def test_coordinate_property_is_longitude_first(self):
        for placement in self.placements:
            self.assertEqual(
                placement.coordinate, (placement.longitude, placement.latitude)
            )
            self.assertLess(placement.longitude, 0)


class ShortRouteTests(SimpleTestCase):
    def test_route_shorter_than_the_interval_still_gets_both_ends(self):
        profile = measure_geometry(straight_line(2, 5.0))
        placements = generate_checkpoints(profile, Decimal("8"), 25)
        self.assertEqual(
            [(p.kind, p.distance_from_origin_miles) for p in placements],
            [(KIND_ORIGIN, Decimal("0.000")), (KIND_DESTINATION, Decimal("8.000"))],
        )

    def test_route_exactly_one_interval_long_has_no_interval_sample(self):
        profile = measure_geometry(straight_line(2, 12.5))
        placements = generate_checkpoints(profile, Decimal("25"), 25)
        self.assertEqual(kinds_of(placements), [KIND_ORIGIN, KIND_DESTINATION])
        self.assertEqual(distances_of(placements), [Decimal("0.000"), Decimal("25.000")])

    def test_interval_within_tolerance_of_the_end_is_replaced_by_the_destination(self):
        profile = measure_geometry(straight_line(4))
        total = Decimal(25) + DESTINATION_TOLERANCE_MILES
        placements = generate_checkpoints(profile, total, 25)
        self.assertEqual(kinds_of(placements), [KIND_ORIGIN, KIND_DESTINATION])
        self.assertEqual(distances_of(placements), [Decimal("0.000"), Decimal("25.001")])

    def test_without_the_origin_only_destination_facing_checkpoints_remain(self):
        profile = measure_geometry(straight_line(4))
        placements = generate_checkpoints(
            profile, Decimal("100"), 25, include_origin=False
        )
        # Sequences stay contiguous from zero and kind, not sequence, marks the
        # origin, so dropping the origin sample cannot leave a numbering gap.
        self.assertEqual(
            [(p.sequence, p.kind) for p in placements],
            [
                (0, KIND_INTERVAL),
                (1, KIND_INTERVAL),
                (2, KIND_INTERVAL),
                (3, KIND_DESTINATION),
            ],
        )
        self.assertEqual(
            distances_of(placements),
            [Decimal("25.000"), Decimal("50.000"), Decimal("75.000"), Decimal("100.000")],
        )
        self.assertTrue(all(p.owns_segment for p in placements))


class IntervalSpacingTests(SimpleTestCase):
    """Every allowed interval, on routes that do and do not divide evenly."""

    def test_ten_mile_interval_on_a_hundred_mile_route(self):
        profile = measure_geometry(straight_line(4))
        placements = generate_checkpoints(profile, Decimal("100"), 10)
        self.assertEqual(len(placements), 11)
        self.assertEqual(
            distances_of(placements),
            [Decimal(miles).quantize(Decimal("0.001")) for miles in range(0, 101, 10)],
        )

    def test_final_partial_gap_belongs_to_the_destination(self):
        profile = measure_geometry(straight_line(6, 25.0))
        placements = generate_checkpoints(profile, Decimal("120"), 50)
        self.assertEqual(
            distances_of(placements),
            [Decimal("0.000"), Decimal("50.000"), Decimal("100.000"), Decimal("120.000")],
        )
        self.assertEqual(placements[-1].kind, KIND_DESTINATION)

    def test_interval_gaps_are_exact_for_every_allowed_interval(self):
        cases = (
            (Decimal("100"), 10),
            (Decimal("100"), 25),
            (Decimal("100"), 50),
            (Decimal("137.5"), 25),
            (Decimal("125"), 25),
            (Decimal("73.2"), 10),
        )
        profile = measure_geometry(straight_line(6, 25.0))
        for total, interval in cases:
            with self.subTest(total=total, interval=interval):
                placements = generate_checkpoints(profile, total, interval)
                samples = [p for p in placements if p.kind == KIND_INTERVAL]
                gaps = [
                    later.distance_from_origin_miles - earlier.distance_from_origin_miles
                    for earlier, later in zip(samples, samples[1:])
                ]
                self.assertTrue(
                    all(gap == Decimal(interval).quantize(Decimal("0.001")) for gap in gaps),
                    gaps,
                )
                self.assertLessEqual(
                    placements[-1].distance_from_origin_miles,
                    total.quantize(Decimal("0.001")),
                )
                self.assertEqual(placements[-1].distance_from_origin_miles, total)


class PlacementAlongGeometryTests(SimpleTestCase):
    """Criterion A plus B: coordinates come from distance along the line."""

    def test_single_segment_route(self):
        profile = measure_geometry(straight_line(1, 100.0))
        self.assertEqual(profile.vertex_count, 2)
        placements = generate_checkpoints(profile, Decimal("100"), 25)
        self.assertEqual(len(placements), 5)
        longitudes = [p.longitude for p in placements]
        self.assertEqual(longitudes, sorted(longitudes))
        self.assertNotEqual(longitudes[1], longitudes[2])

    def test_multi_segment_route_is_sampled_across_both_parts(self):
        part_a = straight_line(3, 25.0)
        # Second part starts exactly where the first one ends, then bends north.
        part_b = [part_a[-1]] + [
            (lng, lat + 0.5) for lng, lat in straight_line(3, 25.0)[1:]
        ]
        multi = MultiLineString(
            LineString(*part_a, srid=4326),
            LineString(*part_b, srid=4326),
            srid=4326,
        )
        profile = measure_geometry(multi)
        self.assertGreater(profile.total_miles, Decimal("100"))
        placements = generate_checkpoints(profile, profile.total_miles, 25)
        self.assertEqual(placements[0].coordinate, profile.coordinates[0])
        self.assertEqual(placements[-1].coordinate, profile.coordinates[-1])
        self.assertEqual(kinds_of(placements)[-1], KIND_DESTINATION)
        self.assertEqual(distances_of(placements), sorted(distances_of(placements)))
        # Latitudes must move north as the sample crosses into the second part.
        self.assertGreater(placements[-1].latitude, placements[0].latitude)

    def test_a_checkpoint_falls_between_two_vertices(self):
        profile = measure_geometry(straight_line(1, 50.0))
        placement = generate_checkpoints(profile, Decimal("50"), 25)[1]
        self.assertEqual(placement.distance_from_origin_miles, Decimal("25.000"))
        start, end = profile.coordinates[0][0], profile.coordinates[1][0]
        self.assertAlmostEqual(placement.longitude, (start + end) / 2, places=5)

    def test_checkpoint_positions_match_the_mileage_they_claim(self):
        # The haversine distance from the origin to each sampled coordinate must
        # reproduce the checkpoint's own mileage: proof of distance-based placement.
        profile = measure_geometry(uneven_line())
        total = profile.total_miles
        placements = generate_checkpoints(profile, total, 10)
        for placement in placements[1:-1]:
            with self.subTest(miles=placement.distance_from_origin_miles):
                measured = haversine_miles(
                    profile.coordinates[0], placement.coordinate
                )
                self.assertLess(
                    abs(measured - placement.distance_from_origin_miles), Decimal("0.02")
                )

    def test_uneven_vertex_spacing_does_not_snap_to_the_next_vertex(self):
        profile = measure_geometry(uneven_line())
        placement = generate_checkpoints(profile, profile.total_miles, 25)[1]
        # Mile 25 lives inside the long final segment (cumulative 1.999..54.372).
        self.assertGreater(Decimal("25"), profile.cumulative_miles[2])
        self.assertLess(Decimal("25"), profile.cumulative_miles[3])
        self.assertGreater(placement.longitude, profile.coordinates[2][0])
        # Index-based sampling would have left the sample near vertex 1 or 2
        # (about -73.99 / -73.97) instead of pushing it into the long hop.
        self.assertGreater(placement.longitude, -73.6)
        measured = haversine_miles(profile.coordinates[0], placement.coordinate)
        self.assertLess(abs(measured - Decimal("25")), Decimal("0.05"))

    def test_provider_distance_longer_than_the_geometry_is_scaled(self):
        profile = measure_geometry(straight_line(4))
        placements = generate_checkpoints(profile, Decimal("120"), 25)
        self.assertEqual(
            distances_of(placements),
            [
                Decimal("0.000"),
                Decimal("25.000"),
                Decimal("50.000"),
                Decimal("75.000"),
                Decimal("100.000"),
                Decimal("120.000"),
            ],
        )
        # Every sample sits at the same fraction of the delivered line as it does
        # of the provider's reported distance.
        for placement in placements:
            with self.subTest(miles=placement.distance_from_origin_miles):
                expected = coordinate_at_miles(
                    profile,
                    profile.total_miles
                    * placement.distance_from_origin_miles
                    / Decimal("120"),
                )
                self.assertEqual(placement.coordinate, expected)
        self.assertEqual(placements[-1].coordinate, profile.coordinates[-1])

    def test_provider_distance_shorter_than_the_geometry_never_overruns(self):
        profile = measure_geometry(straight_line(4))
        placements = generate_checkpoints(profile, Decimal("60"), 25)
        self.assertTrue(
            all(p.distance_from_origin_miles <= Decimal("60") for p in placements)
        )
        self.assertEqual(placements[-1].coordinate, profile.coordinates[-1])

    def test_fraction_along_is_consistent_with_the_placed_distance(self):
        profile = measure_geometry(straight_line(4))
        placements = generate_checkpoints(profile, Decimal("100"), 25)
        for placement in placements:
            with self.subTest(sequence=placement.sequence):
                geometry_miles = (
                    placement.distance_from_origin_miles
                    * profile.total_miles
                    / Decimal("100")
                )
                expected = placement.distance_from_origin_miles / Decimal("100")
                self.assertLess(
                    abs(fraction_along(profile, geometry_miles) - expected),
                    Decimal("0.001"),
                )


class InvalidInputTests(SimpleTestCase):
    """Criterion A/B: unusable geometry or mileage is refused, not guessed."""

    def test_zero_length_geometry_is_rejected(self):
        with self.assertRaises(GeometryError):
            build_checkpoints([(0.0, 0.0), (0.0, 0.0)], Decimal("100"), 25)

    def test_single_vertex_geometry_is_rejected(self):
        with self.assertRaises(GeometryError):
            build_checkpoints([(0.0, 0.0)], Decimal("100"), 25)

    def test_unrounded_route_distance_is_normalized_before_sampling(self):
        # A measured geometry total carries far more digits than stored mileage.
        # Sampling uses the stored figure, so the destination checkpoint always
        # equals the route distance that gets persisted and never overruns it.
        profile = measure_geometry(uneven_line())
        placements = generate_checkpoints(profile, profile.total_miles, 25)
        destination = placements[-1]
        self.assertEqual(destination.distance_from_origin_miles, quantize_miles(profile.total_miles))
        self.assertEqual(
            destination.distance_from_origin_miles,
            destination.distance_from_origin_miles.quantize(Decimal("0.001")),
        )
        self.assertTrue(
            all(p.distance_from_origin_miles <= destination.distance_from_origin_miles for p in placements)
        )

    def test_route_too_short_to_represent_after_rounding_is_rejected(self):
        profile = measure_geometry(straight_line(1, 100.0))
        with self.assertRaises(ValueError):
            generate_checkpoints(profile, Decimal("0.0004"), 25)

    def test_non_positive_or_non_numeric_route_distance_is_rejected(self):
        profile = measure_geometry(straight_line(4))
        for bad in (Decimal("0"), Decimal("-10"), 0, None, "abc", True):
            with self.subTest(route_miles=bad):
                with self.assertRaises(ValueError):
                    generate_checkpoints(profile, bad, 25)

    def test_an_unmeasured_profile_is_refused(self):
        with self.assertRaises(GeometryError):
            generate_checkpoints(straight_line(4), Decimal("100"), 25)

    def test_build_checkpoints_returns_the_profile_and_the_placements(self):
        profile, placements = build_checkpoints(
            LineString(*straight_line(4), srid=4326), Decimal("100"), 25
        )
        self.assertEqual(profile.vertex_count, 5)
        self.assertEqual(len(placements), 5)


class EnumDriftTests(SimpleTestCase):
    """``kind`` strings are persisted, so they may not drift from ``enums``."""

    def test_kinds_match_the_database_choices(self):
        self.assertEqual(
            {KIND_ORIGIN, KIND_INTERVAL, KIND_DESTINATION},
            {value for value in CheckpointKind},
        )

    def test_placements_use_declared_kinds(self):
        profile = measure_geometry(straight_line(4))
        for placement in generate_checkpoints(profile, Decimal("100"), 25):
            self.assertIn(placement.kind, [value for value in CheckpointKind])


class RiskEngineHandoffTests(SimpleTestCase):
    """Criterion D: placements are exactly what ``score_route`` consumes."""

    def setUp(self):
        self.profile = measure_geometry(straight_line(4))
        self.placements = generate_checkpoints(self.profile, Decimal("100"), 25)

    def test_scores_carry_sequence_distance_and_ownership(self):
        risk = evaluate_checkpoint(Decimal("10"), Decimal("0"), Decimal("0"))
        scores = to_checkpoint_scores(
            self.placements, {p.sequence: risk for p in self.placements}
        )
        self.assertEqual(len(scores), len(self.placements))
        for score, placement in zip(scores, self.placements):
            with self.subTest(sequence=placement.sequence):
                self.assertEqual(score.sequence, placement.sequence)
                self.assertEqual(
                    score.distance_from_origin_miles,
                    placement.distance_from_origin_miles,
                )
                self.assertEqual(score.owns_segment, placement.owns_segment)
                self.assertIs(score.risk, risk)

    def test_a_missing_risk_is_reported_rather_than_defaulted(self):
        risk = evaluate_checkpoint(Decimal("10"), Decimal("0"), Decimal("0"))
        partial = {p.sequence: risk for p in self.placements[1:]}
        with self.assertRaises(ValueError):
            to_checkpoint_scores(self.placements, partial)

    def test_placeholders_are_unknown_never_low(self):
        scores = checkpoints_without_risk(self.placements)
        levels = {score.risk.combined.level.value for score in scores}
        self.assertEqual(levels, {"unknown"})

    def test_generated_checkpoints_attribute_every_route_mile(self):
        risk = evaluate_checkpoint(Decimal("10"), Decimal("0"), Decimal("0"))
        metrics = score_route(
            Decimal("100"),
            to_checkpoint_scores(
                self.placements, {p.sequence: risk for p in self.placements}
            ),
        )
        # 4 owned segments of 25 miles: the origin sample contributes none.
        self.assertEqual(len(metrics.segments), 4)
        self.assertEqual(metrics.low_miles, Decimal("100.000"))
        self.assertEqual(metrics.scored_miles, Decimal("100.000"))
        self.assertTrue(metrics.weather_data_complete)
        attributed = sum(
            (segment.length_miles for segment in metrics.segments), Decimal("0")
        )
        self.assertEqual(attributed, Decimal("100.000"))

    def test_unsampled_checkpoints_attribute_every_mile_as_unknown(self):
        metrics = score_route(
            Decimal("100"), checkpoints_without_risk(self.placements)
        )
        self.assertEqual(metrics.unknown_miles, Decimal("100.000"))
        self.assertEqual(metrics.scored_miles, Decimal("0.000"))
        self.assertFalse(metrics.weather_data_complete)
        self.assertIsNone(metrics.average_risk_score)


class NoRiskLogicDuplicatedTests(SimpleTestCase):
    """Criterion D: the geometry layer must not own classification or ranking."""

    FORBIDDEN = ("classify_", "score_route", "rank_routes", "matching_band")

    def test_module_exposes_no_rule_functions(self):
        offenders = [
            name
            for name in vars(checkpoint_service)
            if any(name.startswith(token) or name == token for token in self.FORBIDDEN)
        ]
        self.assertEqual(offenders, [])

    def test_no_rule_module_is_imported(self):
        lines = (SERVICES_DIR / "checkpoint_service.py").read_text(
            encoding="utf-8"
        ).splitlines()
        offenders = [
            line.strip()
            for line in lines
            if line.strip().startswith(("import ", "from "))
            and "risk_engine" in line
            and any(
                token in line
                for token in ("thresholds", "classification", "scoring", "recommendation")
            )
        ]
        self.assertEqual(offenders, [])


#: 2026-12-09 02:30 UTC, three hours forty minutes before the sample arrival.
DEPARTURE = datetime(2026, 12, 9, 2, 30, tzinfo=timezone.utc)
TOTAL_SECONDS = 13200


class PlannedRouteIntegrationTests(SimpleTestCase):
    """Criteria A-D together: the composition layer in ``route_service``.

    This lives in the checkpoint test module on purpose: the point being proved
    is that placed checkpoints, their arrival times and the risk engine inputs
    all line up for one normalised provider route.
    """

    def payload(self, **overrides):
        data = {
            "provider": "here",
            "route_index": 1,
            "coordinates": straight_line(4),
            "distance_miles": Decimal("100"),
            "duration_seconds": TOTAL_SECONDS,
            "provider_route_id": "route-a",
        }
        data.update(overrides)
        return data

    def plan(self, **overrides):
        return plan_route(self.payload(**overrides), DEPARTURE, 25)

    def test_geometry_is_preserved_as_a_srid_4326_line(self):
        planned = self.plan()
        self.assertIsInstance(planned.geometry, LineString)
        self.assertEqual(planned.geometry.srid, 4326)
        self.assertEqual(planned.geometry.geom_type, "LineString")
        # Every delivered vertex survives, in order, unresampled.
        self.assertEqual(tuple(planned.geometry.coords), tuple(straight_line(4)))

    def test_geojson_output_is_longitude_first(self):
        payload = self.plan().geojson()
        self.assertEqual(payload["type"], "LineString")
        self.assertEqual(payload["coordinates"][0][0], NYC_LNG)
        self.assertEqual(payload["coordinates"][0][1], NYC_LAT)

    def test_checkpoint_points_are_srid_4326_longitude_first(self):
        planned = self.plan()
        for checkpoint in planned.checkpoints:
            with self.subTest(sequence=checkpoint.sequence):
                self.assertEqual(checkpoint.point.srid, 4326)
                self.assertEqual(checkpoint.point.x, checkpoint.longitude)
                self.assertEqual(checkpoint.point.y, checkpoint.latitude)

    def test_documented_checkpoint_table_is_produced(self):
        planned = self.plan()
        self.assertEqual(
            [
                (c.sequence, c.kind, c.distance_from_origin_miles)
                for c in planned.checkpoints
            ],
            [
                (0, KIND_ORIGIN, Decimal("0.000")),
                (1, KIND_INTERVAL, Decimal("25.000")),
                (2, KIND_INTERVAL, Decimal("50.000")),
                (3, KIND_INTERVAL, Decimal("75.000")),
                (4, KIND_DESTINATION, Decimal("100.000")),
            ],
        )
        self.assertEqual(planned.checkpoint_count, 5)
        self.assertEqual(planned.interval_checkpoint_count, 3)
        self.assertFalse(planned.origin.owns_segment)
        self.assertTrue(planned.destination.owns_segment)

    def test_arrival_times_span_departure_to_arrival(self):
        planned = self.plan()
        self.assertEqual(planned.origin.estimated_arrival_at, DEPARTURE)
        self.assertEqual(
            planned.destination.estimated_arrival_at,
            DEPARTURE + timedelta(seconds=TOTAL_SECONDS),
        )
        self.assertEqual(planned.estimated_arrival_at, planned.destination.estimated_arrival_at)
        stamps = [c.estimated_arrival_at for c in planned.checkpoints]
        self.assertEqual(stamps, sorted(stamps))
        for stamp in stamps:
            self.assertEqual(stamp.utcoffset(), timedelta(0))

    def test_every_checkpoint_records_the_arrival_method(self):
        planned = self.plan()
        self.assertEqual(planned.arrival_time_method, "distance_interpolation")
        for checkpoint in planned.checkpoints:
            self.assertEqual(checkpoint.arrival_time_method, "distance_interpolation")

    def test_provider_segment_timings_change_the_method_and_the_numbers(self):
        # A slower first 25 miles than a constant-speed model would predict.
        planned = self.plan(
            segment_timings=[(25, 3000), (100, TOTAL_SECONDS)],
        )
        self.assertEqual(planned.arrival_time_method, "provider_segments")
        self.assertEqual(
            [c.elapsed_seconds for c in planned.checkpoints],
            [0, 3000, 6400, 9800, TOTAL_SECONDS],
        )
        self.assertNotEqual(
            [c.elapsed_seconds for c in planned.checkpoints],
            [0, 3300, 6600, 9900, TOTAL_SECONDS],
        )
        for checkpoint in planned.checkpoints:
            self.assertEqual(checkpoint.arrival_time_method, "provider_segments")
        self.assertFalse(
            any("distance interpolation" in warning for warning in planned.warnings)
        )

    def test_the_estimated_method_is_always_disclosed_in_the_warnings(self):
        planned = self.plan()
        self.assertTrue(
            any("distance interpolation" in warning for warning in planned.warnings),
            planned.warnings,
        )

    def test_a_provider_distance_far_from_the_geometry_is_reported(self):
        planned = self.plan(distance_miles=Decimal("200"))
        self.assertTrue(
            any("differs from the" in warning for warning in planned.warnings),
            planned.warnings,
        )
        # The mileage still follows the provider, and the destination still sits
        # on the delivered line.
        self.assertEqual(planned.destination.distance_from_origin_miles, Decimal("200.000"))
        self.assertEqual(planned.geometry.coords[-1], tuple(straight_line(4)[-1]))

    def test_provider_distance_is_normalized_before_anything_uses_it(self):
        # Regression: an unrounded provider figure used to make the destination
        # checkpoint sit past the end of the route the ETA service was told
        # about, and the arrival pass would refuse to run.
        planned = self.plan(distance_miles=Decimal("100.00049"))
        self.assertEqual(planned.distance_miles, Decimal("100.000"))
        self.assertEqual(planned.destination.distance_from_origin_miles, Decimal("100.000"))
        self.assertEqual(
            planned.destination.estimated_arrival_at,
            DEPARTURE + timedelta(seconds=TOTAL_SECONDS),
        )

    def test_checkpoints_are_exactly_what_score_route_consumes(self):
        planned = self.plan()
        risk = evaluate_checkpoint(Decimal("10"), Decimal("0"), Decimal("0"))
        scores = planned.to_checkpoint_scores(
            {c.sequence: risk for c in planned.checkpoints}
        )
        metrics = score_route(planned.distance_miles, scores)
        self.assertEqual(len(metrics.segments), 4)
        self.assertEqual(metrics.low_miles, Decimal("100.000"))
        self.assertEqual(metrics.scored_miles, planned.distance_miles)
        self.assertTrue(metrics.weather_data_complete)
        self.assertEqual(
            sum((s.length_miles for s in metrics.segments), Decimal("0")),
            planned.distance_miles,
        )

    def test_invalid_payloads_are_refused(self):
        for overrides in (
            {"route_index": 0},
            {"route_index": 1000},
            {"distance_miles": Decimal("0")},
            {"distance_miles": Decimal("-10")},
            {"distance_miles": Decimal("0.0001")},
            {"duration_seconds": 0},
            {"duration_seconds": -5},
            {"coordinates": [(NYC_LNG, NYC_LAT)]},
            {"coordinates": [(NYC_LNG, NYC_LAT), (NYC_LNG, NYC_LAT)]},
        ):
            with self.subTest(overrides=list(overrides)):
                # Geometry problems surface through the one planner error type.
                with self.assertRaises(RoutePlanningError):
                    self.plan(**overrides)

    def test_missing_keys_and_wrong_types_are_refused(self):
        for bad in (None, "route", {}, {"coordinates": straight_line(4)}):
            with self.subTest(bad=bad):
                with self.assertRaises(RoutePlanningError):
                    plan_route(bad, DEPARTURE, 25)

    def test_only_documented_intervals_are_accepted(self):
        with self.assertRaises(ValueError):
            plan_route(self.payload(), DEPARTURE, 15)

    def test_naive_departure_is_refused_and_explains_the_cause(self):
        with self.assertRaises(RoutePlanningError) as caught:
            plan_route(
                self.payload(),
                datetime(2026, 12, 9, 2, 30),
                25,
            )
        self.assertIsInstance(caught.exception.__cause__, ArrivalTimeError)

    def test_origin_sample_can_be_excluded(self):
        planned = plan_route(self.payload(), DEPARTURE, 25, include_origin=False)
        self.assertEqual(
            [c.kind for c in planned.checkpoints],
            [KIND_INTERVAL, KIND_INTERVAL, KIND_INTERVAL, KIND_DESTINATION],
        )
        self.assertIsNone(planned.origin)

    def test_provider_route_accepts_instances_and_dicts(self):
        route = ProviderRoute.parse(self.payload())
        self.assertIsInstance(route, ProviderRoute)
        self.assertIs(ProviderRoute.parse(route), route)
        self.assertEqual(ProviderRoute.parse(route).distance_miles, Decimal("100"))

    def test_every_alternative_is_planned_independently(self):
        routes = [
            self.payload(route_index=index, provider_route_id=f"route-{index}")
            for index in (1, 2, 3)
        ]
        planned = plan_routes(routes, DEPARTURE, 25)
        self.assertEqual([r.route_index for r in planned], [1, 2, 3])
        self.assertEqual([r.provider_route_id for r in planned], ["route-1", "route-2", "route-3"])
        for route in planned:
            self.assertEqual(route.checkpoint_count, 5)
            self.assertEqual(route.destination.distance_from_origin_miles, Decimal("100.000"))

    def test_no_alternatives_is_an_error_rather_than_an_empty_result(self):
        for bad in (None, []):
            with self.subTest(bad=bad):
                with self.assertRaises(RoutePlanningError):
                    plan_routes(bad, DEPARTURE, 25)
