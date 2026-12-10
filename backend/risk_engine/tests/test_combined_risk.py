"""
Combined checkpoint risk tests (docs/07 7.4, docs/09 9.1, amendment 4).

The rule under test is: classify each condition independently, apply the load
rules to wind, then take the highest severity. Amended behaviour: if *any*
required condition is missing, the combined level becomes ``unknown`` while the
individual known classifications are preserved rather than discarded.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import SimpleTestCase

from risk_engine.services import (
    LOAD_RULE_NO_TRAVEL,
    RiskLevel,
    combined_risk,
    evaluate_checkpoint,
)

from .helpers import risk_for

CLEAR = {"wind": Decimal("10"), "rain": Decimal("0"), "snow": Decimal("0")}


def checkpoint(wind=None, rain=None, snow=None, load=None):
    return risk_for(wind=wind, rain=rain, snow=snow, load=load)


class HighestSeverityWinsTests(SimpleTestCase):
    """The documented deterministic combination rule."""

    def test_representative_combinations(self):
        cases = (
            # wind, rain, snow, expected combined level
            (Decimal("10"), Decimal("0.02"), Decimal("0"), RiskLevel.LOW),
            (Decimal("30"), Decimal("0.02"), Decimal("0"), RiskLevel.MODERATE),
            (Decimal("10"), Decimal("0.30"), Decimal("0"), RiskLevel.HIGH),
            (Decimal("10"), Decimal("0.02"), Decimal("1.5"), RiskLevel.HIGH),
            (Decimal("46"), Decimal("0.60"), Decimal("0"), RiskLevel.SEVERE),
            (Decimal("10"), Decimal("0.02"), Decimal("2.5"), RiskLevel.SEVERE),
            (Decimal("60"), Decimal("0.02"), Decimal("0"), RiskLevel.NO_TRAVEL),
            (Decimal("10"), Decimal("1.5"), Decimal("0"), RiskLevel.NO_TRAVEL),
            (Decimal("10"), Decimal("0.02"), Decimal("3.5"), RiskLevel.NO_TRAVEL),
            (Decimal("46"), Decimal("0.6"), Decimal("2.5"), RiskLevel.SEVERE),
            (Decimal("36"), Decimal("0.3"), Decimal("1.5"), RiskLevel.HIGH),
        )
        for wind, rain, snow, expected in cases:
            with self.subTest(wind=wind, rain=rain, snow=snow):
                result = checkpoint(wind=wind, rain=rain, snow=snow)
                self.assertEqual(result.combined_level, expected)

    def test_no_travel_dominates_every_other_condition(self):
        result = checkpoint(wind=Decimal("60"), rain=Decimal("0"), snow=Decimal("2.5"))
        self.assertEqual(result.combined_level, RiskLevel.NO_TRAVEL)
        self.assertTrue(result.has_no_travel)

    def test_severe_dominates_high_and_moderate_and_low(self):
        result = checkpoint(wind=Decimal("46"), rain=Decimal("0.3"), snow=Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.SEVERE)

    def test_combination_is_independent_of_argument_order(self):
        forward = combined_risk(
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).wind,
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).rain,
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).snow,
        )
        reversed_ = combined_risk(
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).snow,
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).rain,
            checkpoint(wind=Decimal("46"), rain=Decimal("0.02"), snow=Decimal("0")).wind,
        )
        self.assertEqual(forward.level, RiskLevel.SEVERE)
        self.assertEqual(reversed_.level, RiskLevel.SEVERE)

    def test_combining_nothing_yields_unknown(self):
        self.assertEqual(combined_risk().level, RiskLevel.UNKNOWN)

    def test_load_rule_is_visible_in_the_combined_result(self):
        result = checkpoint(wind=Decimal("50"), rain=Decimal("0"), snow=Decimal("0"), load=Decimal("35000"))
        self.assertEqual(result.combined_level, RiskLevel.NO_TRAVEL)
        self.assertEqual(result.wind.load_rule_applied, LOAD_RULE_NO_TRAVEL)


class MissingConditionBecomesUnknownTests(SimpleTestCase):
    """Amendment 4: any missing required condition -> combined Unknown."""

    def test_missing_wind_makes_combined_unknown(self):
        result = checkpoint(wind=None, rain=Decimal("0.3"), snow=Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)
        self.assertEqual(result.unknown_conditions, ("wind",))

    def test_missing_rain_makes_combined_unknown(self):
        result = checkpoint(wind=Decimal("60"), rain=None, snow=Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)
        self.assertEqual(result.unknown_conditions, ("rain",))

    def test_missing_snow_makes_combined_unknown(self):
        result = checkpoint(wind=Decimal("10"), rain=Decimal("0"), snow=None)
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)
        self.assertEqual(result.unknown_conditions, ("snow",))

    def test_high_or_severe_known_conditions_still_become_unknown(self):
        # A missing value must not be masked by an otherwise severe checkpoint.
        result = checkpoint(wind=Decimal("50"), rain=Decimal("0.6"), snow=None)
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)

    def test_every_missing_condition_is_listed_in_argument_order(self):
        result = checkpoint(wind=None, rain=None, snow=None)
        self.assertEqual(result.unknown_conditions, ("wind", "rain", "snow"))
        self.assertFalse(result.combined.is_complete)
        self.assertFalse(result.combined.is_partial)


class KnownClassificationsArePreservedTests(SimpleTestCase):
    """Unknown combined risk must not erase the readings we do have."""

    def test_known_conditions_keep_their_own_levels(self):
        result = checkpoint(wind=Decimal("60"), rain=Decimal("0.3"), snow=None)
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)
        self.assertEqual(result.wind.level, RiskLevel.NO_TRAVEL)
        self.assertEqual(result.rain.level, RiskLevel.HIGH)
        self.assertEqual(result.snow.level, RiskLevel.UNKNOWN)

    def test_conditions_are_returned_even_when_combined_is_unknown(self):
        result = checkpoint(wind=Decimal("10"), rain=None, snow=Decimal("2.5"))
        self.assertEqual(len(result.combined.conditions), 3)
        self.assertEqual(
            [condition.condition for condition in result.combined.conditions],
            ["wind", "rain", "snow"],
        )

    def test_unknown_values_are_kept_as_none_not_zero(self):
        result = checkpoint(wind=None, rain=None, snow=None)
        self.assertIsNone(result.wind.value)
        self.assertIsNone(result.rain.value)
        self.assertIsNone(result.snow.value)

    def test_known_no_travel_still_restricts_the_route_when_another_value_is_missing(self):
        result = checkpoint(wind=Decimal("60"), rain=None, snow=Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)
        self.assertTrue(result.has_no_travel)

    def test_partial_unknown_does_not_report_a_no_travel_when_none_is_seen(self):
        result = checkpoint(wind=Decimal("10"), rain=None, snow=Decimal("0"))
        self.assertFalse(result.has_no_travel)


class WeatherStatusTests(SimpleTestCase):
    """complete / partial / unavailable surface to storage and the API."""

    def test_all_three_conditions_known_is_complete(self):
        result = checkpoint(wind=Decimal("10"), rain=Decimal("0"), snow=Decimal("0"))
        self.assertEqual(result.weather_status, "complete")
        self.assertTrue(result.is_weather_complete)
        self.assertTrue(result.combined.is_complete)

    def test_one_missing_among_known_values_is_partial(self):
        result = checkpoint(wind=Decimal("10"), rain=None, snow=Decimal("0"))
        self.assertEqual(result.weather_status, "partial")
        self.assertTrue(result.combined.is_partial)
        self.assertFalse(result.is_weather_complete)

    def test_two_missing_is_still_partial(self):
        result = checkpoint(wind=Decimal("10"), rain=None, snow=None)
        self.assertEqual(result.weather_status, "partial")

    def test_all_missing_is_unavailable(self):
        result = checkpoint(wind=None, rain=None, snow=None)
        self.assertEqual(result.weather_status, "unavailable")

    def test_invalid_values_count_as_missing_not_low(self):
        result = checkpoint(wind=Decimal("-5"), rain=Decimal("NaN"), snow=Decimal("0"))
        self.assertEqual(result.weather_status, "partial")
        self.assertEqual(result.combined_level, RiskLevel.UNKNOWN)

    def test_status_strings_match_the_django_enum(self):
        from routing.enums import WeatherStatus

        produced = set()
        for kwargs in (
            CLEAR | {"rain": None, "snow": None},
            CLEAR | {"rain": None},
            dict(CLEAR),
        ):
            produced.add(checkpoint(**kwargs).weather_status)
        self.assertTrue(produced.issubset({status.value for status in WeatherStatus}))


class CheckpointShapeTests(SimpleTestCase):
    """The engine hands the orchestration layer a stable, plain-object shape."""

    def test_conditions_expose_exactly_wind_rain_snow(self):
        result = checkpoint(wind=Decimal("10"), rain=Decimal("0"), snow=Decimal("0"))
        self.assertEqual(
            [condition.condition for condition in result.conditions],
            ["wind", "rain", "snow"],
        )

    def test_evaluate_checkpoint_matches_the_explicit_pipeline(self):
        from risk_engine.services import classify_rain_rate, classify_snow_rate, classify_wind_speed

        wind, rain, snow = Decimal("50"), Decimal("0.6"), Decimal("0.7")
        manual = combined_risk(
            classify_wind_speed(wind, Decimal("35000")),
            classify_rain_rate(rain),
            classify_snow_rate(snow),
        )
        automatic = evaluate_checkpoint(wind, rain, snow, Decimal("35000"))
        self.assertEqual(automatic.combined_level, manual.level)
        self.assertEqual(automatic.combined_level, RiskLevel.NO_TRAVEL)

    def test_load_defaults_to_none_so_plain_classification_still_works(self):
        result = checkpoint(wind=Decimal("50"), rain=Decimal("0"), snow=Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.SEVERE)
