"""
Distance-weighted route scoring tests (docs/07 7.5-7.6, docs/09 9.1).

Acceptance criterion 6 is the core of this file: the risk of checkpoint *i*
covers the segment from checkpoint ``i-1`` up to checkpoint ``i``, the origin
sample owns no segment, and every route mile is attributed exactly once.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import SimpleTestCase

from risk_engine.services import (
    RiskLevel,
    quantize_miles,
    quantize_score,
    score_route,
)

from .helpers import sample

# Weather triples that land squarely in the middle of each documented band.
CLEAR = {"wind": Decimal("10"), "rain": Decimal("0"), "snow": Decimal("0")}
MODERATE = {"wind": Decimal("30"), "rain": Decimal("0.15"), "snow": Decimal("0")}
HIGH = {"wind": Decimal("40"), "rain": Decimal("0"), "snow": Decimal("1.5")}
SEVERE = {"wind": Decimal("46"), "rain": Decimal("0"), "snow": Decimal("0")}
NO_TRAVEL = {"wind": Decimal("60"), "rain": Decimal("0"), "snow": Decimal("0")}
MISSING = {"wind": None, "rain": None, "snow": None}


def clear(sequence, distance, **kwargs):
    return sample(sequence, distance, **CLEAR, **kwargs)


def moderate(sequence, distance, **kwargs):
    return sample(sequence, distance, **MODERATE, **kwargs)


def high(sequence, distance, **kwargs):
    return sample(sequence, distance, **HIGH, **kwargs)


def severe(sequence, distance, **kwargs):
    return sample(sequence, distance, **SEVERE, **kwargs)


def no_travel(sequence, distance, **kwargs):
    return sample(sequence, distance, **NO_TRAVEL, **kwargs)


def unknown(sequence, distance, **kwargs):
    return sample(sequence, distance, **MISSING, **kwargs)


class SegmentAttributionTests(SimpleTestCase):
    """Checkpoint i owns (i-1, i] and nothing else."""

    def test_each_checkpoint_covers_the_span_since_the_previous_one(self):
        metrics = score_route(
            Decimal("100"),
            [
                moderate(1, 25),
                high(2, 50),
                clear(3, 75),
                severe(4, 100),
            ],
        )
        self.assertEqual(
            [(s.sequence, s.start_distance_miles, s.end_distance_miles, s.level) for s in metrics.segments],
            [
                (1, Decimal("0"), Decimal("25"), RiskLevel.MODERATE),
                (2, Decimal("25"), Decimal("50"), RiskLevel.HIGH),
                (3, Decimal("50"), Decimal("75"), RiskLevel.LOW),
                (4, Decimal("75"), Decimal("100"), RiskLevel.SEVERE),
            ],
        )

    def test_first_interval_checkpoint_covers_the_route_start(self):
        # A 25-mile interval on a 100-mile route still begins at mile 0, because
        # the first checkpoint at 25 owns 0-25 (docs/06 6.2).
        metrics = score_route(Decimal("100"), [severe(1, 25), clear(2, 50), clear(3, 75), clear(4, 100)])
        self.assertEqual(metrics.severe_miles, Decimal("25"))
        self.assertEqual(metrics.low_miles, Decimal("75"))

    def test_origin_sample_is_excluded_from_segment_ownership(self):
        # docs/06 6.2: the origin sample is informational, so it is marked as
        # not owning a segment and never appears as a segment owner.
        metrics = score_route(
            Decimal("100"),
            [no_travel(0, 0, owns_segment=False), severe(1, 50), clear(2, 100)],
        )
        self.assertEqual([segment.sequence for segment in metrics.segments], [1, 2])
        self.assertEqual(metrics.severe_miles, Decimal("50"))
        self.assertEqual(metrics.low_miles, Decimal("50"))
        self.assertEqual(metrics.no_travel_miles, Decimal("0"))

    def test_zero_length_span_never_creates_a_segment(self):
        metrics = score_route(Decimal("100"), [clear(0, 0), clear(1, 100)])
        self.assertEqual(len(metrics.segments), 1)
        self.assertEqual(metrics.segments[0].start_distance_miles, Decimal("0"))
        self.assertEqual(metrics.segments[0].end_distance_miles, Decimal("100"))

    def test_dangerous_origin_sample_does_not_restrict_the_route(self):
        # The origin reading is informational; it must not create No Travel miles.
        metrics = score_route(
            Decimal("100"),
            [no_travel(0, 0, owns_segment=False), clear(1, 50), clear(2, 100)],
        )
        self.assertFalse(metrics.contains_no_travel)
        self.assertEqual(metrics.no_travel_miles, Decimal("0"))
        self.assertEqual(metrics.low_miles, Decimal("100"))

    def test_segments_are_contiguous_without_gaps_or_overlap(self):
        metrics = score_route(
            Decimal("213.75"),
            [clear(1, 10), moderate(2, 35), high(3, 40), severe(4, 120), no_travel(5, 200), clear(6, 213.75)],
        )
        cursor = Decimal("0")
        for segment in metrics.segments:
            self.assertEqual(segment.start_distance_miles, cursor)
            self.assertGreater(segment.length_miles, Decimal("0"))
            cursor = segment.end_distance_miles
        self.assertEqual(cursor, Decimal("213.75"))

    def test_input_order_does_not_change_attribution(self):
        ordered = [moderate(1, 25), high(2, 50), severe(3, 75), clear(4, 100)]
        shuffled = [ordered[2], ordered[0], ordered[3], ordered[1]]
        self.assertEqual(
            [(s.sequence, s.length_miles) for s in score_route(Decimal("100"), ordered).segments],
            [(s.sequence, s.length_miles) for s in score_route(Decimal("100"), shuffled).segments],
        )

    def test_duplicate_distance_does_not_produce_a_negative_or_double_counted_segment(self):
        metrics = score_route(Decimal("100"), [clear(1, 50), severe(2, 50), clear(3, 100)])
        self.assertEqual(metrics.attributed_miles, Decimal("100"))
        self.assertEqual(metrics.severe_miles, Decimal("0"))

    def test_checkpoint_past_the_route_end_is_clamped(self):
        metrics = score_route(Decimal("100"), [severe(1, 150)])
        self.assertEqual(metrics.severe_miles, Decimal("100"))
        self.assertEqual(metrics.attributed_miles, Decimal("100"))

    def test_mileage_beyond_the_last_checkpoint_is_unknown_not_assumed_safe(self):
        # Stage 3 always emits a destination endpoint, so this only happens for
        # deliberately truncated input. Those miles stay accounted for, but as
        # Unknown rather than inheriting the Severe reading (docs/10 10.4).
        metrics = score_route(Decimal("100"), [severe(1, 80)])
        self.assertEqual(metrics.severe_miles, Decimal("80"))
        self.assertEqual(metrics.unknown_miles, Decimal("20"))
        self.assertFalse(metrics.weather_data_complete)
        self.assertFalse(metrics.has_unattributed_miles)

    def test_uncovered_tail_miles_never_produce_a_low_only_route(self):
        # An all-clear 40-mile prefix must not make the remaining 60 miles Low.
        metrics = score_route(Decimal("100"), [clear(1, 40)])
        self.assertEqual(metrics.low_miles, Decimal("40"))
        self.assertEqual(metrics.unknown_miles, Decimal("60"))
        self.assertEqual(metrics.scored_miles, Decimal("40"))
        self.assertFalse(metrics.weather_data_complete)

    def test_no_checkpoints_at_all_leaves_every_mile_unknown(self):
        metrics = score_route(Decimal("100"), [])
        self.assertEqual(metrics.unknown_miles, Decimal("100"))
        self.assertIsNone(metrics.average_risk_score)
        self.assertFalse(metrics.weather_data_complete)


class NoDoubleCountTests(SimpleTestCase):
    """Acceptance criterion 6: no mile is counted twice."""

    def test_category_miles_always_sum_to_the_route_distance(self):
        cases = (
            (Decimal("100"), [clear(1, 100)]),
            (Decimal("100"), [no_travel(1, 50), clear(2, 100)]),
            (Decimal("100"), [unknown(1, 50), clear(2, 100)]),
            (Decimal("213.75"), [moderate(1, 15), high(2, 90), severe(3, 213.75)]),
            (Decimal("480"), [clear(i, Decimal(i * 10)) for i in range(1, 49)]),
        )
        for distance, checkpoints in cases:
            with self.subTest(distance=distance):
                metrics = score_route(distance, checkpoints)
                self.assertEqual(metrics.attributed_miles, distance)
                self.assertFalse(metrics.has_unattributed_miles)

    def test_sum_of_segment_lengths_equals_route_distance(self):
        metrics = score_route(
            Decimal("150"),
            [clear(1, 30), severe(2, 60), unknown(3, 90), no_travel(4, 120), moderate(5, 150)],
        )
        self.assertEqual(sum(s.length_miles for s in metrics.segments), Decimal("150"))


class DistanceWeightedAverageTests(SimpleTestCase):
    """docs/07 7.5: weight by segment length, not checkpoint count."""

    def test_worked_example_scores_150_over_100_miles(self):
        # 25 mi Moderate (1) + 25 mi High (2) + 25 mi Low (0) + 25 mi Severe (3)
        # = 150 risk-miles / 100 scored miles = 1.5
        metrics = score_route(
            Decimal("100"),
            [moderate(1, 25), high(2, 50), clear(3, 75), severe(4, 100)],
        )
        self.assertEqual(metrics.scored_miles, Decimal("100"))
        self.assertEqual(metrics.average_risk_score, Decimal("1.5"))

    def test_checkpoint_count_weighting_would_give_a_different_answer(self):
        # 90 mi Low then 10 mi Severe: length weighting gives 0.3, a flat
        # average over two checkpoints would give 1.5.
        metrics = score_route(Decimal("100"), [clear(1, 90), severe(2, 100)])
        self.assertEqual(metrics.average_risk_score, Decimal("0.3"))

    def test_long_safe_route_does_not_hide_a_short_dangerous_segment(self):
        long_clean = score_route(
            Decimal("500"), [clear(i, Decimal(i * 50)) for i in range(1, 11)]
        )
        short_danger = score_route(
            Decimal("500"), [clear(1, 495), severe(2, 500)]
        )
        self.assertEqual(long_clean.severe_miles, Decimal("0"))
        self.assertEqual(short_danger.severe_miles, Decimal("5"))
        self.assertGreater(short_danger.average_risk_score, long_clean.average_risk_score)

    def test_no_travel_miles_are_excluded_from_the_average(self):
        # docs/07 7.5: No Travel is a route restriction, not a score.
        metrics = score_route(Decimal("100"), [severe(1, 50), no_travel(2, 100)])
        self.assertEqual(metrics.scored_miles, Decimal("50"))
        self.assertEqual(metrics.average_risk_score, Decimal("3"))
        self.assertEqual(metrics.no_travel_miles, Decimal("50"))
        self.assertTrue(metrics.contains_no_travel)

    def test_unknown_miles_are_excluded_from_the_average(self):
        metrics = score_route(Decimal("100"), [clear(1, 50), unknown(2, 100)])
        self.assertEqual(metrics.scored_miles, Decimal("50"))
        self.assertEqual(metrics.unknown_miles, Decimal("50"))
        self.assertEqual(metrics.average_risk_score, Decimal("0"))

    def test_route_with_nothing_scored_has_no_average(self):
        metrics = score_route(Decimal("100"), [no_travel(1, 50), unknown(2, 100)])
        self.assertEqual(metrics.scored_miles, Decimal("0"))
        self.assertIsNone(metrics.average_risk_score)

    def test_average_is_decimal_not_float(self):
        metrics = score_route(Decimal("7"), [moderate(1, 7)])
        self.assertIsInstance(metrics.average_risk_score, Decimal)
        # 1 * 7 / 7 is exactly 1; a float path could drift.
        self.assertEqual(metrics.average_risk_score, Decimal("1"))

    def test_repeating_average_stays_exact_rather_than_rounding_early(self):
        metrics = score_route(Decimal("3"), [moderate(1, 1), severe(2, 3)])
        # (1*1 + 3*2) / 3 = 7/3
        self.assertEqual(metrics.average_risk_score, Decimal("7") / Decimal("3"))


class CategoryMilesTests(SimpleTestCase):

    def test_each_category_is_reported_separately(self):
        metrics = score_route(
            Decimal("600"),
            [
                clear(1, 100),
                moderate(2, 200),
                high(3, 300),
                severe(4, 400),
                no_travel(5, 500),
                unknown(6, 600),
            ],
        )
        self.assertEqual(metrics.low_miles, Decimal("100"))
        self.assertEqual(metrics.moderate_miles, Decimal("100"))
        self.assertEqual(metrics.high_miles, Decimal("100"))
        self.assertEqual(metrics.severe_miles, Decimal("100"))
        self.assertEqual(metrics.no_travel_miles, Decimal("100"))
        self.assertEqual(metrics.unknown_miles, Decimal("100"))

    def test_known_no_travel_under_an_unknown_combined_level_still_restricts(self):
        # Amendment 4 interaction: the combined level is Unknown (snow missing)
        # but the wind reading is a real No Travel, so the route is restricted.
        metrics = score_route(
            Decimal("100"),
            [
                sample(1, 100, wind=Decimal("60"), rain=Decimal("0"), snow=None),
            ],
        )
        self.assertEqual(metrics.unknown_miles, Decimal("100"))
        self.assertTrue(metrics.contains_no_travel)

    def test_no_travel_miles_are_not_counted_as_severe_miles(self):
        metrics = score_route(Decimal("100"), [no_travel(1, 100)])
        self.assertEqual(metrics.no_travel_miles, Decimal("100"))
        self.assertEqual(metrics.severe_miles, Decimal("0"))


class WeatherCompletenessTests(SimpleTestCase):

    def test_complete_when_every_mile_is_classified(self):
        metrics = score_route(Decimal("100"), [severe(1, 50), clear(2, 100)])
        self.assertTrue(metrics.weather_data_complete)

    def test_incomplete_when_any_mile_is_unknown(self):
        metrics = score_route(Decimal("100"), [clear(1, 50), unknown(2, 100)])
        self.assertFalse(metrics.weather_data_complete)

    def test_partial_checkpoint_weather_makes_the_route_incomplete(self):
        metrics = score_route(
            Decimal("100"), [sample(1, 100, wind=Decimal("10"), rain=Decimal("0"), snow=None)]
        )
        self.assertFalse(metrics.weather_data_complete)
        self.assertEqual(metrics.unknown_miles, Decimal("100"))


class RouteDistanceValidationTests(SimpleTestCase):

    def test_zero_route_distance_is_rejected(self):
        with self.assertRaises(ValueError):
            score_route(Decimal("0"), [clear(1, 0)])

    def test_negative_route_distance_is_rejected(self):
        with self.assertRaises(ValueError):
            score_route(Decimal("-10"), [clear(1, 10)])

    def test_missing_route_distance_is_rejected(self):
        with self.assertRaises(ValueError):
            score_route(None, [clear(1, 10)])

    def test_non_numeric_route_distance_is_rejected(self):
        with self.assertRaises(ValueError):
            score_route("about a hundred", [clear(1, 10)])

    def test_decimal_string_distance_is_accepted(self):
        metrics = score_route("100", [clear(1, 100)])
        self.assertEqual(metrics.route_distance_miles, Decimal("100"))


class QuantizationTests(SimpleTestCase):
    """Rounding happens at the boundary, half-up, and never on ``None``."""

    def test_miles_round_half_up_to_three_places(self):
        self.assertEqual(quantize_miles(Decimal("1.2345")), Decimal("1.235"))
        self.assertEqual(quantize_miles(Decimal("1.2344")), Decimal("1.234"))
        self.assertEqual(quantize_miles(Decimal("0")), Decimal("0.000"))

    def test_scores_round_half_up_to_four_places(self):
        self.assertEqual(quantize_score(Decimal("1.23455")), Decimal("1.2346"))
        self.assertEqual(quantize_score(Decimal("0.333333")), Decimal("0.3333"))

    def test_none_is_preserved(self):
        self.assertIsNone(quantize_miles(None))
        self.assertIsNone(quantize_score(None))
