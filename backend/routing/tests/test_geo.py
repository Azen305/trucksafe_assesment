"""
Geometry measurement and distance-based interpolation tests (docs/06 6.2).

Covers: [lng, lat] ordering, SRID 4326 handling, haversine cumulative distance,
interpolation by distance rather than vertex index, uneven vertex spacing,
multi-part geometries and invalid geometry rejection.
"""

from __future__ import annotations

from decimal import Decimal
import math
from pathlib import Path

from django.contrib.gis.geos import LineString, MultiLineString, Point
from django.test import SimpleTestCase

from routing import services as routing_services
from routing.services.geo import (
    EARTH_RADIUS_KM,
    EARTH_RADIUS_MILES,
    KM_PER_MILE,
    GeometryError,
    coordinate_at_miles,
    coordinate_sequence,
    fraction_along,
    geojson_linestring,
    haversine_miles,
    measure_geometry,
    quantize_coordinate,
    quantize_miles,
    validate_coordinate,
    validate_sequence,
)

SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

# A straight east-west line through New York City at ~40.71 degrees north.
NYC_LAT = 40.7128
NYC_LNG = -74.0060

#: Miles covered by one degree of longitude at NYC_LAT, measured with the very
#: formula under test so the fixtures stay self-consistent.
MILES_PER_DEGREE_LNG_NYC = float(haversine_miles((NYC_LNG, NYC_LAT), (NYC_LNG + 1, NYC_LAT)))


def east_west_line(vertex_count: int, miles_per_hop: float) -> list[tuple[float, float]]:
    """A line whose vertices are evenly spaced in longitude."""
    step = miles_per_hop / MILES_PER_DEGREE_LNG_NYC
    return [(NYC_LNG + index * step, NYC_LAT) for index in range(vertex_count)]


class CoordinateOrderTests(SimpleTestCase):
    """Acceptance criterion A: longitude first, everywhere."""

    def test_pair_is_read_as_longitude_then_latitude(self):
        lng, lat = validate_coordinate((-74.006, 40.7128))
        self.assertEqual(lng, -74.006)
        self.assertEqual(lat, 40.7128)

    def test_mapping_form_uses_named_keys(self):
        self.assertEqual(validate_coordinate({"lng": -71.0589, "lat": 42.3601}), (-71.0589, 42.3601))

    def test_elevation_component_is_ignored(self):
        self.assertEqual(validate_coordinate((-74.006, 40.7128, 12.5)), (-74.006, 40.7128))

    def test_geojson_linestring_is_longitude_first(self):
        payload = geojson_linestring(((-74.006, 40.7128), (-71.0589, 42.3601)))
        self.assertEqual(payload["type"], "LineString")
        self.assertEqual(payload["coordinates"][0], [-74.006, 40.7128])
        self.assertLess(payload["coordinates"][0][0], payload["coordinates"][0][1])

    def test_out_of_range_values_are_rejected(self):
        for bad in ((-180.5, 0.0), (180.5, 0.0), (0.0, 90.5), (0.0, -90.5)):
            with self.subTest(bad=bad):
                with self.assertRaises(GeometryError):
                    validate_coordinate(bad)

    def test_non_numeric_or_missing_coordinates_are_rejected(self):
        for bad in (None, (), (1.0,), "a,b", {"lng": 1}, (float("nan"), 0.0), (0.0, float("inf"))):
            with self.subTest(bad=bad):
                with self.assertRaises(GeometryError):
                    validate_coordinate(bad)

    def test_sequence_requires_at_least_two_points(self):
        with self.assertRaises(GeometryError):
            validate_sequence([(-74.006, 40.7128)])
        self.assertEqual(len(validate_sequence([(-74.0, 40.7), (-73.0, 41.0)])), 2)


class HaversineTests(SimpleTestCase):

    def test_one_degree_of_latitude(self):
        distance = haversine_miles((0.0, 0.0), (0.0, 1.0))
        self.assertAlmostEqual(float(distance), 69.0934, places=3)

    def test_one_degree_of_longitude_shrinks_with_latitude(self):
        equator = haversine_miles((0.0, 0.0), (1.0, 0.0))
        sixty_north = haversine_miles((0.0, 60.0), (1.0, 60.0))
        self.assertAlmostEqual(float(equator), 69.0934, places=3)
        # cos(60 deg) is exactly 0.5, so the distance must halve.
        self.assertAlmostEqual(float(sixty_north), float(equator) / 2, places=3)

    def test_returns_decimal_and_is_symmetric(self):
        distance = haversine_miles((-74.006, 40.7128), (-71.0589, 42.3601))
        self.assertIsInstance(distance, Decimal)
        self.assertEqual(distance, haversine_miles((-71.0589, 42.3601), (-74.006, 40.7128)))

    def test_identical_points_are_zero_miles(self):
        self.assertEqual(haversine_miles((5.0, 5.0), (5.0, 5.0)), Decimal("0"))

    def test_known_city_pair_is_plausible(self):
        # New York to Boston great-circle distance is about 190 miles.
        distance = haversine_miles((-74.0060, 40.7128), (-71.0589, 42.3601))
        self.assertTrue(Decimal("189") < distance < Decimal("191"), distance)

    def test_earth_radius_is_the_wgs84_mean(self):
        # The literal constant must agree with the documented derivation:
        # IUGG mean radius 6371.0088 km over the international mile.
        expected = Decimal("6371.0088") / Decimal("1.609344")
        self.assertEqual(EARTH_RADIUS_KM, Decimal("6371.0088"))
        self.assertEqual(KM_PER_MILE, Decimal("1.609344"))
        self.assertAlmostEqual(float(EARTH_RADIUS_MILES), float(expected), places=6)

    def test_invalid_input_is_rejected_before_measuring(self):
        with self.assertRaises(GeometryError):
            haversine_miles((0.0, 91.0), (1.0, 0.0))


class GeometryExtractionTests(SimpleTestCase):
    """Provider lines arrive as GeoDjango geometry, GeoJSON or plain pairs."""

    def test_geodjango_linestring_coords_are_preserved_in_order(self):
        line = LineString((-74.006, 40.7128), (-73.5, 41.0), (-71.0589, 42.3601), srid=4326)
        coordinates = coordinate_sequence(line)
        self.assertEqual(coordinates[0][0], -74.006)
        self.assertEqual(len(coordinates), 3)
        self.assertEqual(line.srid, 4326)

    def test_multilinestring_is_flattened_into_one_continuous_line(self):
        multi = MultiLineString(
            LineString((-74.0, 40.7), (-73.0, 41.0), srid=4326),
            LineString((-73.0, 41.0), (-72.0, 41.5), srid=4326),
            srid=4326,
        )
        coordinates = coordinate_sequence(multi)
        self.assertEqual(len(coordinates), 4)
        self.assertEqual(coordinates[1], (-73.0, 41.0))

    def test_geojson_and_plain_sequences_are_accepted(self):
        payload = {"type": "LineString", "coordinates": [[-74.0, 40.7], [-73.0, 41.0]]}
        self.assertEqual(coordinate_sequence(payload), ((-74.0, 40.7), (-73.0, 41.0)))
        self.assertEqual(
            coordinate_sequence([[-74.0, 40.7], [-73.0, 41.0]]), ((-74.0, 40.7), (-73.0, 41.0))
        )

    def test_geojson_multilinestring_is_flattened(self):
        payload = {
            "type": "MultiLineString",
            "coordinates": [[[-74.0, 40.7], [-73.0, 41.0]], [[-73.0, 41.0], [-72.0, 41.5]]],
        }
        self.assertEqual(len(coordinate_sequence(payload)), 4)

    def test_unsupported_shapes_are_rejected(self):
        for bad in (None, "not a line", 42, {"type": "Point"}):
            with self.subTest(bad=bad):
                with self.assertRaises(GeometryError):
                    coordinate_sequence(bad)

    def test_a_point_geometry_cannot_be_measured_as_a_route(self):
        with self.assertRaises(GeometryError):
            coordinate_sequence(Point(-74.006, 40.7128, srid=4326))


class CumulativeDistanceTests(SimpleTestCase):

    def test_cumulative_distances_start_at_zero_and_increase(self):
        profile = measure_geometry(east_west_line(5, 25.0))
        self.assertEqual(profile.cumulative_miles[0], Decimal("0"))
        self.assertEqual(profile.vertex_count, 5)
        for earlier, later in zip(profile.cumulative_miles, profile.cumulative_miles[1:]):
            self.assertGreater(later, earlier)

    def test_total_equals_the_sum_of_segments(self):
        profile = measure_geometry(east_west_line(6, 17.3))
        self.assertEqual(profile.total_miles, sum(profile.segment_miles, Decimal("0")))

    def test_even_spacing_measures_the_expected_length(self):
        profile = measure_geometry(east_west_line(5, 25.0))
        self.assertAlmostEqual(float(profile.total_miles), 100.0, places=1)

    def one_degree_miles(self) -> Decimal:
        return Decimal(str(MILES_PER_DEGREE_LNG_NYC))

    def test_uneven_vertex_spacing_is_preserved_not_resampled(self):
        # Two close vertices about a mile apart, then one huge final hop. The
        # long segment must survive measurement so distance interpolation can
        # later find a checkpoint inside it.
        step = Decimal("1") / self.one_degree_miles()
        coordinates = [
            (NYC_LNG, NYC_LAT),
            (NYC_LNG + float(step), NYC_LAT),
            (NYC_LNG + float(step * 2), NYC_LAT),
            (NYC_LNG + float(step * 2) + 1.0, NYC_LAT),
        ]
        profile = measure_geometry(coordinates)
        self.assertEqual(len(profile.coordinates), 4)
        self.assertAlmostEqual(float(profile.segment_miles[0]), 1.0, places=2)
        self.assertAlmostEqual(float(profile.segment_miles[1]), 1.0, places=2)
        self.assertGreater(profile.segment_miles[2], Decimal("50"))
        self.assertAlmostEqual(
            float(profile.segment_miles[2]), MILES_PER_DEGREE_LNG_NYC, places=1
        )

    def test_duplicate_consecutive_vertices_add_zero_length_segments(self):
        coordinates = [(-74.0, 40.7), (-74.0, 40.7), (-73.0, 41.0)]
        profile = measure_geometry(coordinates)
        self.assertEqual(profile.segment_miles[0], Decimal("0"))
        self.assertGreater(profile.total_miles, Decimal("0"))

    def test_zero_length_geometry_is_rejected(self):
        with self.assertRaises(GeometryError):
            measure_geometry([(-74.0, 40.7), (-74.0, 40.7)])

    def test_single_vertex_geometry_is_rejected(self):
        with self.assertRaises(GeometryError):
            measure_geometry([(-74.0, 40.7)])

    def test_geos_geometry_is_accepted_directly(self):
        line = LineString(*east_west_line(3, 30.0), srid=4326)
        profile = measure_geometry(line)
        self.assertAlmostEqual(float(profile.total_miles), 60.0, places=1)

    def test_multi_segment_geometry_is_one_continuous_line(self):
        # A route delivered as two parts is measured end to end, so cumulative
        # distance carries across the join instead of restarting.
        part_a = east_west_line(3, 30.0)
        part_b = [(part_a[-1][0], part_a[-1][1]), (-72.0, NYC_LAT)]
        multi = MultiLineString(
            LineString(*part_a, srid=4326),
            LineString(*part_b, srid=4326),
            srid=4326,
        )
        profile = measure_geometry(multi)
        self.assertEqual(profile.vertex_count, 5)
        self.assertEqual(len(profile.segment_miles), 4)
        # The shared join vertex contributes zero length, then the next hop runs on.
        self.assertEqual(profile.segment_miles[2], Decimal("0"))
        self.assertGreater(profile.segment_miles[3], Decimal("0"))
        self.assertGreater(profile.total_miles, Decimal("60"))
        self.assertEqual(
            profile.total_miles,
            profile.cumulative_miles[4],
        )


class DistanceInterpolationTests(SimpleTestCase):
    """Criterion A: interpolate by distance, not by vertex index."""

    def uneven_profile(self):
        step = Decimal("1") / Decimal(str(MILES_PER_DEGREE_LNG_NYC))
        return measure_geometry(
            [
                (NYC_LNG, NYC_LAT),
                (NYC_LNG + float(step), NYC_LAT),
                (NYC_LNG + float(step * 2), NYC_LAT),
                (NYC_LNG + float(step * 2) + 1.0, NYC_LAT),
            ]
        )

    def test_endpoints_are_returned_exactly(self):
        profile = self.uneven_profile()
        self.assertEqual(coordinate_at_miles(profile, Decimal("0")), profile.coordinates[0])
        self.assertEqual(
            coordinate_at_miles(profile, profile.total_miles), profile.coordinates[-1]
        )

    def test_endpoints_are_returned_verbatim(self):
        # The provider's own end vertices must survive unrounded, otherwise the
        # origin/destination checkpoints drift off the delivered line.
        coordinates = [
            (-74.0061234567891, 40.7128123456789),
            (-73.5, 41.0),
            (-72.25897654321, 41.25123456789),
        ]
        profile = measure_geometry(coordinates)
        self.assertEqual(coordinate_at_miles(profile, Decimal("0")), profile.coordinates[0])
        self.assertEqual(
            coordinate_at_miles(profile, profile.total_miles), profile.coordinates[-1]
        )

    def test_beyond_the_end_clamps_to_the_destination(self):
        profile = self.uneven_profile()
        self.assertEqual(
            coordinate_at_miles(profile, profile.total_miles + Decimal("10")),
            profile.coordinates[-1],
        )

    def test_midpoint_of_a_segment_lands_halfway(self):
        profile = measure_geometry(east_west_line(2, 50.0))
        lng, lat = coordinate_at_miles(profile, Decimal("25"))
        start_lng, end_lng = profile.coordinates[0][0], profile.coordinates[1][0]
        self.assertAlmostEqual(lng, (start_lng + end_lng) / 2, places=5)
        self.assertAlmostEqual(lat, NYC_LAT, places=6)

    def test_a_checkpoint_between_two_vertices_uses_that_segments_span(self):
        profile = self.uneven_profile()
        target = Decimal("25")
        lng, _ = coordinate_at_miles(profile, target)
        # Mile 25 falls inside the long final segment, not near vertex 2.
        self.assertGreater(target, profile.cumulative_miles[2])
        self.assertLess(target, profile.cumulative_miles[3])
        fraction = (target - profile.cumulative_miles[2]) / (
            profile.cumulative_miles[3] - profile.cumulative_miles[2]
        )
        expected = profile.coordinates[2][0] + float(fraction) * (
            profile.coordinates[3][0] - profile.coordinates[2][0]
        )
        # 6 dp coordinate rounding, so this should agree almost exactly.
        self.assertAlmostEqual(lng, expected, places=5)

    def test_interpolation_by_index_would_be_wrong_here(self):
        # Guards the requirement itself. Index-based sampling of the same uneven
        # line would place mile 25 near vertex 1 (about -73.98), not -73.52.
        profile = self.uneven_profile()
        distance_based, _ = coordinate_at_miles(profile, Decimal("25"))
        fraction_of_vertices = 25 / float(profile.total_miles) * (len(profile.coordinates) - 1)
        index_based = profile.coordinates[1][0] + (fraction_of_vertices - 1) * (
            profile.coordinates[2][0] - profile.coordinates[1][0]
        )
        self.assertGreater(abs(distance_based - index_based), 0.4)

    def test_interpolated_positions_stay_monotonic_along_the_line(self):
        profile = measure_geometry(east_west_line(4, 30.0))
        longitudes = [
            coordinate_at_miles(profile, Decimal(miles))[0]
            for miles in (0, 10, 20, 30, 31, 59, 60, 89, 90)
        ]
        self.assertEqual(longitudes, sorted(longitudes))

    def test_measured_distance_to_an_interpolated_point_matches_the_target(self):
        profile = measure_geometry(east_west_line(3, 40.0))
        for target in (15, 40, 63, 79):
            lng, lat = coordinate_at_miles(profile, Decimal(target))
            actual = haversine_miles(profile.coordinates[0], (lng, lat))
            with self.subTest(target=target):
                # 6 dp coordinate rounding is about 0.1 m, far inside 0.02 mi.
                self.assertLess(abs(actual - Decimal(target)), Decimal("0.02"))

    def test_interpolated_positions_are_rounded_to_six_places(self):
        # Mid-line placement is deterministic: 6 dp is about 0.1 m.
        profile = measure_geometry(east_west_line(3, 40.0))
        lng, lat = coordinate_at_miles(profile, Decimal("55.5"))
        self.assertEqual(lng, quantize_coordinate(lng))
        self.assertEqual(lat, quantize_coordinate(lat))
        self.assertGreater(lng, profile.coordinates[1][0])
        self.assertLess(lng, profile.coordinates[2][0])

    def test_negative_distance_is_rejected(self):
        profile = measure_geometry(east_west_line(3, 40.0))
        with self.assertRaises(GeometryError):
            coordinate_at_miles(profile, Decimal("-1"))

    def test_zero_length_segment_never_divides_by_zero(self):
        coordinates = [(-74.0, 40.7), (-74.0, 40.7), (-73.0, 40.7), (-72.0, 40.7)]
        profile = measure_geometry(coordinates)
        lng, _ = coordinate_at_miles(profile, Decimal("0"))
        self.assertTrue(math.isfinite(lng))


class FractionTests(SimpleTestCase):

    def test_fractions_are_clamped_to_the_unit_interval(self):
        profile = measure_geometry(east_west_line(3, 50.0))
        self.assertEqual(fraction_along(profile, Decimal("0")), Decimal("0"))
        self.assertEqual(fraction_along(profile, profile.total_miles), Decimal("1"))
        self.assertEqual(fraction_along(profile, profile.total_miles * 2), Decimal("1"))
        self.assertEqual(fraction_along(profile, Decimal("-5")), Decimal("0"))

    def test_halfway_distance_is_half_the_fraction(self):
        # Three vertices two hops apart -> 120 miles of line, mile 60 is halfway.
        profile = measure_geometry(east_west_line(3, 60.0))
        self.assertAlmostEqual(float(profile.total_miles), 120.0, places=1)
        self.assertAlmostEqual(
            float(fraction_along(profile, Decimal("60"))), 0.5, places=3
        )


class QuantizationTests(SimpleTestCase):

    def test_miles_round_half_up(self):
        self.assertEqual(quantize_miles(Decimal("12.3455")), Decimal("12.346"))
        self.assertEqual(quantize_miles(Decimal("12.3454")), Decimal("12.345"))

    def test_coordinates_round_half_up_to_six_places(self):
        self.assertEqual(quantize_coordinate(-74.0060005), -74.006001)
        self.assertEqual(quantize_coordinate(-74.0), -74.0)


class GeometryServiceIndependenceTests(SimpleTestCase):
    """Criterion D: geometry services must not own risk logic or talk to networks."""

    #: Importing a rule or a classification function from the risk engine would
    #: mean the geometry layer duplicates it. Only the plain CheckpointScore
    #: container is allowed.
    FORBIDDEN_RISK_IMPORTS = (
        "thresholds",
        "classification",
        "scoring",
        "recommendation",
        "classify_",
        "score_route",
        "rank_routes",
    )
    FORBIDDEN_NETWORK_IMPORTS = ("requests", "httpx", "urllib", "socket")

    def import_lines(self, name: str) -> list[str]:
        return [
            line.strip()
            for line in (SERVICES_DIR / name).read_text(encoding="utf-8").splitlines()
            if line.strip().startswith(("import ", "from "))
        ]

    def test_no_network_or_provider_imports(self):
        offenders: list[str] = []
        for name in (
            "geo.py",
            "checkpoint_service.py",
            "arrival_time_service.py",
            "route_service.py",
        ):
            offenders.extend(
                f"{name}: {line}"
                for line in self.import_lines(name)
                if any(token in line for token in self.FORBIDDEN_NETWORK_IMPORTS)
            )
        self.assertEqual(offenders, [])

    def test_no_risk_rules_are_duplicated(self):
        offenders: list[str] = []
        for name in ("geo.py", "checkpoint_service.py", "arrival_time_service.py"):
            offenders.extend(
                f"{name}: {line}"
                for line in self.import_lines(name)
                if "risk_engine" in line
                and any(token in line for token in self.FORBIDDEN_RISK_IMPORTS)
            )
        self.assertEqual(offenders, [])

    def test_geo_functions_work_on_plain_tuples(self):
        # No model instance or queryset is needed anywhere in this module.
        self.assertGreater(haversine_miles((0.0, 0.0), (0.0, 1.0)), Decimal("0"))

    def test_package_reexports_resolve(self):
        # ``routing.services.__all__`` is the surface Stages 5 and 6 will use.
        missing = [
            name for name in routing_services.__all__ if not hasattr(routing_services, name)
        ]
        self.assertEqual(missing, [])
        self.assertEqual(len(routing_services.__all__), len(set(routing_services.__all__)))
