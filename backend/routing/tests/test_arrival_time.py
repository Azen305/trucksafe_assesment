"""
Arrival-time estimation tests (docs/06 6.3, Stage 3 acceptance criterion C).

Both documented methods are exercised:

* ``provider_segments``      - piecewise-linear over provider duration milestones,
* ``distance_interpolation`` - cumulative distance / total distance.

The guarantees under test are the ones the forecast lookup depends on: origin
arrival equals the departure instant, destination arrival equals departure plus
the total duration, timestamps are timezone-aware and normalised to UTC, arrival
times strictly increase, and every estimate records how it was produced.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from routing.enums import ArrivalTimeMethod
from routing.services.arrival_time_service import (
    DISTANCE_COVERAGE_TOLERANCE_MILES,
    METHOD_DISTANCE_INTERPOLATION,
    METHOD_PROVIDER_SEGMENTS,
    ArrivalEstimate,
    ArrivalTimeError,
    ArrivalTiming,
    SegmentTiming,
    estimate_arrival_times,
    normalize_departure,
    route_arrival_time,
)
from routing.services.checkpoint_service import (
    KIND_DESTINATION,
    KIND_INTERVAL,
    KIND_ORIGIN,
    generate_checkpoints,
)
from routing.services.geo import haversine_miles, measure_geometry

NYC_LAT = 40.7128
NYC_LNG = -74.0060
MILES_PER_DEGREE_LNG = float(haversine_miles((NYC_LNG, NYC_LAT), (NYC_LNG + 1, NYC_LAT)))

#: 2026-12-09 02:30 UTC.
DEPARTURE = datetime(2026, 12, 9, 2, 30, tzinfo=timezone.utc)

#: Three hours forty minutes, chosen so a 100 mile route divides cleanly.
TOTAL_SECONDS = 13200


def straight_line(hops: int, miles_per_hop: float = 25.0):
    step = miles_per_hop / MILES_PER_DEGREE_LNG
    return [(NYC_LNG + index * step, NYC_LAT) for index in range(hops + 1)]


def profile(hops: int = 4, miles_per_hop: float = 25.0):
    return measure_geometry(straight_line(hops, miles_per_hop))


@dataclass(frozen=True)
class Marker:
    """Minimal duck-typed checkpoint: the service only reads these attributes."""

    sequence: int
    kind: str
    distance_from_origin_miles: Decimal


def markers(*miles: object) -> list[Marker]:
    values = [Decimal(str(mile)) for mile in miles]
    return [
        Marker(
            sequence=index,
            kind=KIND_ORIGIN if index == 0 else KIND_INTERVAL,
            distance_from_origin_miles=value,
        )
        for index, value in enumerate(values)
    ]


def placed(total: Decimal = Decimal("100"), interval: int = 25):
    """Real checkpoints from Stage 3's own generator."""
    return generate_checkpoints(profile(), total, interval)


def times(timing: ArrivalTiming) -> list[datetime]:
    return [estimate.estimated_arrival_at for estimate in timing.estimates]


class DepartureNormalizationTests(SimpleTestCase):
    """docs/02 2.6: the backend must never assume a timezone for user input."""

    def test_naive_departure_is_rejected(self):
        with self.assertRaises(ArrivalTimeError):
            normalize_departure(datetime(2026, 12, 9, 2, 30))

    def test_non_datetime_is_rejected(self):
        for bad in ("2026-12-09T02:30:00Z", 1765272600, None, object()):
            with self.subTest(bad=bad):
                with self.assertRaises(ArrivalTimeError):
                    normalize_departure(bad)

    def test_aware_departure_is_converted_to_utc(self):
        ist = datetime(2026, 12, 9, 8, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        self.assertEqual(normalize_departure(ist), DEPARTURE)
        self.assertEqual(normalize_departure(ist).utcoffset(), timedelta(0))

    def test_route_arrival_time_adds_the_full_duration(self):
        self.assertEqual(
            route_arrival_time(DEPARTURE, TOTAL_SECONDS),
            datetime(2026, 12, 9, 6, 10, tzinfo=timezone.utc),
        )

    def test_route_arrival_time_rejects_naive_departure(self):
        with self.assertRaises(ArrivalTimeError):
            route_arrival_time(datetime(2026, 12, 9, 2, 30), TOTAL_SECONDS)


class DistanceInterpolationTests(SimpleTestCase):
    """Fallback method: cumulative route distance divided by total route distance."""

    def setUp(self):
        self.checkpoints = placed()
        self.timing = estimate_arrival_times(
            DEPARTURE, Decimal("100"), TOTAL_SECONDS, self.checkpoints
        )

    def test_method_is_recorded(self):
        self.assertIsInstance(self.timing.estimates[0], ArrivalEstimate)
        self.assertEqual(self.timing.method, METHOD_DISTANCE_INTERPOLATION)
        for estimate in self.timing.estimates:
            self.assertEqual(estimate.method, METHOD_DISTANCE_INTERPOLATION)
            self.assertTrue(estimate.is_estimate)

    def test_reason_is_recorded_for_the_fallback(self):
        self.assertTrue(self.timing.fallback_reason)

    def test_origin_arrives_at_the_departure_instant(self):
        origin = self.timing.by_sequence[0]
        self.assertEqual(origin.elapsed_seconds, 0)
        self.assertEqual(origin.estimated_arrival_at, DEPARTURE)

    def test_destination_arrives_at_departure_plus_total_duration(self):
        destination = self.timing.destination
        self.assertEqual(destination.elapsed_seconds, TOTAL_SECONDS)
        self.assertEqual(
            destination.estimated_arrival_at, DEPARTURE + timedelta(seconds=TOTAL_SECONDS)
        )
        self.assertEqual(self.timing.total_elapsed_seconds, TOTAL_SECONDS)

    def test_elapsed_time_is_proportional_to_distance(self):
        self.assertEqual(
            [estimate.elapsed_seconds for estimate in self.timing.estimates],
            [0, 3300, 6600, 9900, 13200],
        )

    def test_arrival_times_are_monotonically_increasing(self):
        stamps = times(self.timing)
        self.assertEqual(stamps, sorted(stamps))
        for earlier, later in zip(stamps, stamps[1:]):
            self.assertGreater(later, earlier)

    def test_every_timestamp_is_aware_and_utc(self):
        for stamp in times(self.timing):
            self.assertIsNotNone(stamp.tzinfo)
            self.assertEqual(stamp.utcoffset(), timedelta(0))

    def test_sequences_and_kinds_are_carried_through(self):
        self.assertEqual(
            [(e.sequence, e.kind) for e in self.timing.estimates],
            [(p.sequence, p.kind) for p in self.checkpoints],
        )

    def test_whole_seconds_are_rounded_half_up(self):
        # 10 s over 8 miles: mile 3 is 3.75 s, which must round to 4.
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("8"),
            10,
            [Marker(0, KIND_ORIGIN, Decimal("0.000")), Marker(1, KIND_INTERVAL, Decimal("3.000")), Marker(2, KIND_DESTINATION, Decimal("8.000"))],
        )
        self.assertEqual([e.elapsed_seconds for e in timing.estimates], [0, 4, 10])

    def test_distances_may_arrive_as_ints_or_strings(self):
        timing = estimate_arrival_times(
            DEPARTURE,
            100,
            float(TOTAL_SECONDS),
            [
                Marker(0, KIND_ORIGIN, Decimal("0.000")),
                Marker(1, KIND_DESTINATION, Decimal("100.000")),
            ],
        )
        self.assertEqual(timing.destination.elapsed_seconds, TOTAL_SECONDS)


class ProviderSegmentTests(SimpleTestCase):
    """Preferred method: the provider's own cumulative duration milestones."""

    #: First 10 miles take 30 minutes (city traffic), miles 10-50 another 30,
    #: then the open road covers miles 50-100 in the remaining 2h40.
    MILESTONES = [
        {"end_distance_miles": "10", "cumulative_seconds": 1800},
        {"end_distance_miles": "50", "cumulative_seconds": 3600},
        {"end_distance_miles": "100", "cumulative_seconds": TOTAL_SECONDS},
    ]

    def setUp(self):
        self.checkpoints = placed()
        self.timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            self.checkpoints,
            segment_timings=self.MILESTONES,
        )

    def test_method_is_recorded_and_no_fallback_reason_kept(self):
        self.assertEqual(self.timing.method, METHOD_PROVIDER_SEGMENTS)
        self.assertEqual(self.timing.fallback_reason, "")
        for estimate in self.timing.estimates:
            self.assertEqual(estimate.method, METHOD_PROVIDER_SEGMENTS)
            self.assertTrue(estimate.is_estimate)

    def test_non_uniform_durations_change_the_middle_of_the_route(self):
        # Distance interpolation would say mile 25 is a quarter of the trip
        # (3300 s). The provider profile says 2475 s: that segment is slower.
        # Mile 75 interpolates inside the fast 50-100 milestone: 3600 + 4800.
        elapsed = [e.elapsed_seconds for e in self.timing.estimates]
        self.assertEqual(elapsed, [0, 2475, 3600, 8400, TOTAL_SECONDS])
        self.assertNotEqual(elapsed, [0, 3300, 6600, 9900, TOTAL_SECONDS])

    def test_each_milestone_span_interpolates_separately(self):
        # Halfway through the first milestone must be half of its own duration,
        # not half of the trip: 5 miles of a 10 mile / 1800 s span is 900 s.
        checkpoints = [
            Marker(0, KIND_ORIGIN, Decimal("0.000")),
            Marker(1, KIND_INTERVAL, Decimal("5.000")),
            Marker(2, KIND_INTERVAL, Decimal("75.000")),
            Marker(3, KIND_DESTINATION, Decimal("100.000")),
        ]
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            checkpoints,
            segment_timings=self.MILESTONES,
        )
        self.assertEqual(
            [e.elapsed_seconds for e in timing.estimates], [0, 900, 8400, TOTAL_SECONDS]
        )

    def test_provider_profile_differs_from_the_constant_speed_assumption(self):
        fallback = estimate_arrival_times(
            DEPARTURE, Decimal("100"), TOTAL_SECONDS, self.checkpoints
        )
        provider_mile25 = self.timing.by_sequence[1].estimated_arrival_at
        fallback_mile25 = fallback.by_sequence[1].estimated_arrival_at
        self.assertLess(provider_mile25, fallback_mile25)
        self.assertEqual(
            (fallback_mile25 - provider_mile25).total_seconds(), 3300 - 2475
        )

    def test_destination_still_lands_exactly_on_the_total_duration(self):
        self.assertEqual(self.timing.destination.elapsed_seconds, TOTAL_SECONDS)
        self.assertEqual(
            self.timing.destination.estimated_arrival_at,
            DEPARTURE + timedelta(seconds=TOTAL_SECONDS),
        )

    def test_origin_still_lands_exactly_on_the_departure(self):
        self.assertEqual(self.timing.by_sequence[0].estimated_arrival_at, DEPARTURE)

    def test_arrival_times_remain_monotonic(self):
        stamps = times(self.timing)
        for earlier, later in zip(stamps, stamps[1:]):
            self.assertGreater(later, earlier)

    def test_last_milestone_may_stop_slightly_short_and_is_snapped(self):
        milestones = [
            SegmentTiming(Decimal("40"), 6000),
            SegmentTiming(Decimal("99.99"), TOTAL_SECONDS - 1),
        ]
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            self.checkpoints,
            segment_timings=milestones,
        )
        self.assertEqual(timing.method, METHOD_PROVIDER_SEGMENTS)
        self.assertEqual(timing.destination.elapsed_seconds, TOTAL_SECONDS)
        self.assertEqual(
            [e.elapsed_seconds for e in timing.estimates],
            [0, 3750, 7200, 10200, TOTAL_SECONDS],
        )

    def test_pairs_and_instances_are_both_accepted(self):
        as_pairs = [(10, 1800), (50, 3600), (100, TOTAL_SECONDS)]
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            self.checkpoints,
            segment_timings=as_pairs,
        )
        self.assertEqual(timing.method, METHOD_PROVIDER_SEGMENTS)
        self.assertEqual(timing.by_sequence[1].elapsed_seconds, 2475)

    def test_segment_timing_parsing(self):
        parsed = SegmentTiming.parse({"end_distance_miles": "12.5", "cumulative_seconds": "600"})
        self.assertEqual(parsed.end_distance_miles, Decimal("12.5"))
        self.assertEqual(parsed.cumulative_seconds, 600)
        self.assertIsInstance(SegmentTiming.parse(parsed), SegmentTiming)
        self.assertEqual(SegmentTiming.parse((Decimal("1"), 2)), SegmentTiming(Decimal("1"), 2))

    def test_segment_timing_rejects_malformed_entries(self):
        for bad in (
            None,
            "ab",
            (1, 2, 3),
            {"end_distance_miles": 1},
            {"cumulative_seconds": 1},
            (1, "x"),
            (float("nan"), 600),
            (float("inf"), 600),
            (Decimal("NaN"), 600),
            (-5, 600),
            (50, -600),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ArrivalTimeError):
                    SegmentTiming.parse(bad)


class ProviderProfileRejectionTests(SimpleTestCase):
    """An untrustworthy provider profile is replaced, never partially used."""

    def setUp(self):
        self.checkpoints = placed()

    def estimate(self, milestones):
        return estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            self.checkpoints,
            segment_timings=milestones,
        )

    def assert_fell_back(self, timing, fragment: str = ""):
        self.assertEqual(timing.method, METHOD_DISTANCE_INTERPOLATION)
        self.assertTrue(timing.fallback_reason)
        if fragment:
            self.assertIn(fragment, timing.fallback_reason)
        # The invariants hold regardless of which method produced the numbers.
        self.assertEqual(timing.by_sequence[0].estimated_arrival_at, DEPARTURE)
        self.assertEqual(timing.destination.elapsed_seconds, TOTAL_SECONDS)
        stamps = times(timing)
        self.assertEqual(stamps, sorted(stamps))

    def test_no_milestones_at_all(self):
        for empty in (None, [], ()):
            with self.subTest(empty=empty):
                self.assert_fell_back(self.estimate(empty), "no segment durations")

    def test_single_milestone_cannot_describe_a_profile(self):
        self.assert_fell_back(
            self.estimate([SegmentTiming(Decimal("100"), TOTAL_SECONDS)]),
            "at least two",
        )

    def test_non_increasing_distances(self):
        self.assert_fell_back(
            self.estimate(
                [SegmentTiming(Decimal("50"), 3600), SegmentTiming(Decimal("50"), 7200)]
            ),
            "distances are not increasing",
        )

    def test_non_increasing_durations(self):
        self.assert_fell_back(
            self.estimate(
                [
                    SegmentTiming(Decimal("50"), 7200),
                    SegmentTiming(Decimal("100"), 3600),
                ]
            ),
            "durations are not increasing",
        )

    def test_profile_that_stops_short_of_the_route_end(self):
        shortfall = Decimal("60")
        self.assertGreater(shortfall, DISTANCE_COVERAGE_TOLERANCE_MILES)
        self.assert_fell_back(
            self.estimate(
                [
                    SegmentTiming(Decimal("20"), 2000),
                    SegmentTiming(shortfall, 6000),
                ]
            ),
            "short of the",
        )

    def test_profile_total_that_disagrees_with_the_route_duration(self):
        self.assert_fell_back(
            self.estimate(
                [
                    SegmentTiming(Decimal("50"), 4000),
                    SegmentTiming(Decimal("100"), TOTAL_SECONDS + 120),
                ]
            ),
            "but the route duration is",
        )

    def test_a_one_second_disagreement_is_tolerated(self):
        timing = self.estimate(
            [
                SegmentTiming(Decimal("50"), 6600),
                SegmentTiming(Decimal("100"), TOTAL_SECONDS - 1),
            ]
        )
        self.assertEqual(timing.method, METHOD_PROVIDER_SEGMENTS)
        self.assertEqual(timing.destination.elapsed_seconds, TOTAL_SECONDS)

    def test_malformed_entry_rejects_the_whole_profile(self):
        self.assert_fell_back(
            self.estimate([SegmentTiming(Decimal("50"), 3600), ("nonsense",)]),
            "provider segment timing",
        )


class MonotonicEnforcementTests(SimpleTestCase):
    def test_rounding_ties_are_nudged_and_explained(self):
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("10"),
            10,
            [
                Marker(0, KIND_ORIGIN, Decimal("0.000")),
                Marker(1, KIND_INTERVAL, Decimal("3.300")),
                Marker(2, KIND_INTERVAL, Decimal("3.400")),
                Marker(3, KIND_DESTINATION, Decimal("10.000")),
            ],
        )
        elapsed = [e.elapsed_seconds for e in timing.estimates]
        # Both 3.3 and 3.4 s round to 3, so the later one is pushed to 4.
        self.assertEqual(elapsed, [0, 3, 4, 10])
        self.assertTrue(timing.by_sequence[2].note)
        # Only the checkpoint that actually moved carries the explanation.
        self.assertEqual(
            [bool(e.note) for e in timing.estimates], [False, False, True, False]
        )
        stamps = times(timing)
        for earlier, later in zip(stamps, stamps[1:]):
            self.assertGreater(later, earlier)

    def test_no_note_when_nothing_had_to_be_adjusted(self):
        timing = estimate_arrival_times(
            DEPARTURE, Decimal("100"), TOTAL_SECONDS, placed()
        )
        self.assertEqual([e.note for e in timing.estimates], [""] * 5)

    def test_duration_too_short_for_every_checkpoint_is_an_error(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(
                DEPARTURE,
                Decimal("10"),
                2,
                [
                    Marker(0, KIND_ORIGIN, Decimal("0.000")),
                    Marker(1, KIND_INTERVAL, Decimal("1.000")),
                    Marker(2, KIND_INTERVAL, Decimal("5.000")),
                    Marker(3, KIND_INTERVAL, Decimal("9.000")),
                    Marker(4, KIND_DESTINATION, Decimal("10.000")),
                ],
            )

    def test_final_intercept_cannot_overtake_the_destination(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(
                DEPARTURE,
                Decimal("10"),
                5,
                [
                    Marker(0, KIND_ORIGIN, Decimal("0.000")),
                    Marker(1, KIND_INTERVAL, Decimal("2.000")),
                    Marker(2, KIND_INTERVAL, Decimal("9.900")),
                    Marker(3, KIND_DESTINATION, Decimal("10.000")),
                ],
            )


class TimezoneConversionTests(SimpleTestCase):
    """Criterion C: tz-aware timestamps, correct across UTC offsets."""

    OFFSETS = (
        ("UTC", timezone.utc),
        ("IST +05:30", timezone(timedelta(hours=5, minutes=30))),
        ("PST -08:00", timezone(timedelta(hours=-8))),
        ("JST +09:00", timezone(timedelta(hours=9))),
        ("New York (DST aware)", ZoneInfo("America/New_York")),
        ("Kathmandu +05:45", timezone(timedelta(hours=5, minutes=45))),
    )

    def test_same_instant_in_different_zones_yields_identical_utc_arrivals(self):
        checkpoints = placed()
        reference = None
        for label, zone in self.OFFSETS:
            with self.subTest(zone=label):
                departure = DEPARTURE.astimezone(zone)
                timing = estimate_arrival_times(
                    departure, Decimal("100"), TOTAL_SECONDS, checkpoints
                )
                stamps = times(timing)
                for stamp in stamps:
                    self.assertIsNotNone(stamp.tzinfo)
                    self.assertEqual(stamp.utcoffset(), timedelta(0))
                self.assertEqual(stamps[0], DEPARTURE)
                self.assertEqual(
                    stamps[-1], DEPARTURE + timedelta(seconds=TOTAL_SECONDS)
                )
                if reference is None:
                    reference = stamps
                else:
                    self.assertEqual(stamps, reference)

    def test_local_wall_clock_is_preserved_when_converting_the_result(self):
        kolkata = ZoneInfo("Asia/Kolkata")
        timing = estimate_arrival_times(
            datetime(2026, 12, 9, 8, 0, tzinfo=kolkata),
            Decimal("100"),
            TOTAL_SECONDS,
            placed(),
        )
        # 08:00 IST is 02:30 UTC; +3h40m is 06:10 UTC, i.e. 11:40 IST.
        self.assertEqual(timing.destination.estimated_arrival_at.astimezone(kolkata).strftime("%H:%M"), "11:40")

    def test_duration_crossing_the_spring_forward_gap_stays_exact(self):
        new_york = ZoneInfo("America/New_York")
        # 01:30 EST on 2026-03-08; clocks jump 02:00 -> 03:00 during the trip.
        departure = datetime(2026, 3, 8, 1, 30, tzinfo=new_york)
        timing = estimate_arrival_times(
            departure,
            Decimal("10"),
            7200,
            [
                Marker(0, KIND_ORIGIN, Decimal("0.000")),
                Marker(1, KIND_INTERVAL, Decimal("5.000")),
                Marker(2, KIND_DESTINATION, Decimal("10.000")),
            ],
        )
        self.assertEqual(
            timing.destination.estimated_arrival_at,
            datetime(2026, 3, 8, 8, 30, tzinfo=timezone.utc),
        )
        local = timing.destination.estimated_arrival_at.astimezone(new_york)
        self.assertEqual(local.strftime("%H:%M"), "04:30")
        self.assertEqual(local.utcoffset(), timedelta(hours=-4))
        self.assertEqual(
            (timing.destination.estimated_arrival_at - departure.astimezone(timezone.utc)).total_seconds(),
            7200,
        )


class CheckpointInputValidationTests(SimpleTestCase):
    def test_no_checkpoints_is_an_error(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(DEPARTURE, Decimal("100"), TOTAL_SECONDS, [])

    def test_non_increasing_checkpoint_distances_are_rejected(self):
        for bad in ((0, 50, 50, 100), (0, 100, 50)):
            with self.subTest(bad=bad):
                with self.assertRaises(ArrivalTimeError):
                    estimate_arrival_times(
                        DEPARTURE, Decimal("100"), TOTAL_SECONDS, markers(*bad)
                    )

    def test_checkpoint_beyond_the_route_end_is_rejected(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(
                DEPARTURE, Decimal("100"), TOTAL_SECONDS, markers(0, 50, 120)
            )

    def test_negative_checkpoint_distance_is_rejected(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(
                DEPARTURE, Decimal("100"), TOTAL_SECONDS, markers(0, -1, 100)
            )

    def test_non_numeric_checkpoint_distance_is_rejected(self):
        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(
                DEPARTURE,
                Decimal("100"),
                TOTAL_SECONDS,
                [Marker(0, KIND_ORIGIN, "not a distance"), Marker(1, KIND_DESTINATION, Decimal("100"))],
            )

    def test_checkpoint_without_a_distance_attribute_is_rejected(self):
        class Bare:
            sequence = 0

        with self.assertRaises(ArrivalTimeError):
            estimate_arrival_times(DEPARTURE, Decimal("100"), TOTAL_SECONDS, [Bare()])

    def test_invalid_route_distance_or_duration_are_rejected(self):
        checkpoints = placed()
        for bad_miles in (Decimal("0"), Decimal("-5"), None, "abc", True):
            with self.subTest(bad_miles=bad_miles):
                with self.assertRaises(ArrivalTimeError):
                    estimate_arrival_times(
                        DEPARTURE, bad_miles, TOTAL_SECONDS, checkpoints
                    )
        for bad_seconds in (0, -1, None, "abc", True):
            with self.subTest(bad_seconds=bad_seconds):
                with self.assertRaises(ArrivalTimeError):
                    estimate_arrival_times(
                        DEPARTURE, Decimal("100"), bad_seconds, checkpoints
                    )

    def test_destination_only_route_is_still_estimated(self):
        timing = estimate_arrival_times(
            DEPARTURE,
            Decimal("100"),
            TOTAL_SECONDS,
            [Marker(0, KIND_DESTINATION, Decimal("100.000"))],
        )
        self.assertEqual([e.elapsed_seconds for e in timing.estimates], [TOTAL_SECONDS])


class GeneratedCheckpointIntegrationTests(SimpleTestCase):
    """Criterion C and D together: Stage 3 output is model-ready."""

    def test_every_generated_checkpoint_receives_exactly_one_estimate(self):
        checkpoints = generate_checkpoints(profile(), Decimal("100"), 25)
        timing = estimate_arrival_times(
            DEPARTURE, Decimal("100"), TOTAL_SECONDS, checkpoints
        )
        self.assertEqual(len(timing.estimates), len(checkpoints))
        self.assertEqual(
            [e.sequence for e in timing.estimates],
            [c.sequence for c in checkpoints],
        )
        self.assertEqual(
            [e.distance_from_origin_miles for e in timing.estimates],
            [c.distance_from_origin_miles for c in checkpoints],
        )
        self.assertEqual(set(timing.by_sequence), {c.sequence for c in checkpoints})

    def test_without_the_origin_the_first_sample_is_not_at_departure(self):
        checkpoints = generate_checkpoints(
            profile(), Decimal("100"), 25, include_origin=False
        )
        timing = estimate_arrival_times(
            DEPARTURE, Decimal("100"), TOTAL_SECONDS, checkpoints
        )
        self.assertEqual(timing.estimates[0].kind, KIND_INTERVAL)
        self.assertGreater(timing.estimates[0].elapsed_seconds, 0)
        self.assertEqual(
            timing.destination.elapsed_seconds,
            TOTAL_SECONDS,
        )

    def test_ten_and_fifty_mile_intervals_keep_the_endpoint_invariants(self):
        for interval in (10, 50):
            with self.subTest(interval=interval):
                checkpoints = generate_checkpoints(profile(10, 25.0), Decimal("250"), interval)
                timing = estimate_arrival_times(
                    DEPARTURE, Decimal("250"), 36000, checkpoints
                )
                self.assertEqual(timing.by_sequence[checkpoints[0].sequence].estimated_arrival_at, DEPARTURE)
                self.assertEqual(timing.destination.elapsed_seconds, 36000)
                stamps = times(timing)
                self.assertEqual(stamps, sorted(stamps))
                self.assertEqual(stamps[0].utcoffset(), timedelta(0))


class MethodEnumDriftTests(SimpleTestCase):
    """Method labels are persisted, so they may not drift from ``enums``."""

    def test_method_strings_match_the_database_choices(self):
        self.assertEqual(
            {METHOD_PROVIDER_SEGMENTS, METHOD_DISTANCE_INTERPOLATION},
            {value for value in ArrivalTimeMethod},
        )
