"""
Load-dependent wind rule tests (docs/07 7.3, docs/09 9.1).

The rules are:
    * Wind >= 55 mph            -> No Travel for any load.
    * Wind 45-54 mph AND load > 30,000 lb -> No Travel.
    * Wind 35-44 mph AND load > 40,000 lb -> Severe.

Acceptance criterion 3 is the strict ``>``: exactly 30,000 lb and exactly
40,000 lb must not trigger the corresponding rule.
"""

from __future__ import annotations

from decimal import Decimal
import inspect

from django.test import SimpleTestCase

from risk_engine.services import (
    HEAVY_LOAD_LB,
    LOAD_RULE_NO_TRAVEL,
    LOAD_RULE_SEVERE,
    REASON_INVALID,
    REASON_MISSING,
    REASON_NEGATIVE,
    VERY_HEAVY_LOAD_LB,
    WARNING_LOAD_UNAVAILABLE,
    RiskLevel,
    classify_rain_rate,
    classify_snow_rate,
    classify_wind_speed,
    evaluate_checkpoint,
)


def wind(value: object, load: object = None):
    return classify_wind_speed(value, load)


class WindOnlyNoTravelTests(SimpleTestCase):
    """Wind >= 55 mph is No Travel regardless of what the load is."""

    def test_no_travel_for_any_load(self):
        loads = (None, Decimal("0"), Decimal("1"), Decimal("30000"), Decimal("40000"), Decimal("80000"))
        for speed in (Decimal("55"), Decimal("55.001"), Decimal("60"), Decimal("120")):
            for load in loads:
                with self.subTest(speed=speed, load=load):
                    result = wind(speed, load)
                    self.assertEqual(result.level, RiskLevel.NO_TRAVEL)
                    self.assertEqual(result.base_level, RiskLevel.NO_TRAVEL)

    def test_no_load_rule_code_is_recorded_for_the_bare_threshold(self):
        # >=55 mph is No Travel from the thresholds themselves, not from a load
        # adjustment, so the explainability field must stay empty.
        result = wind(Decimal("60"), Decimal("50000"))
        self.assertEqual(result.load_rule_applied, "")

    def test_load_is_still_reported_for_transparency(self):
        result = wind(Decimal("60"), Decimal("42000"))
        self.assertEqual(result.load_weight_lb, Decimal("42000"))


class HeavyLoadNoTravelRuleTests(SimpleTestCase):
    """Wind 45-54 mph + load > 30,000 lb -> No Travel."""

    SEVERE_BAND = (Decimal("45"), Decimal("47.5"), Decimal("50"), Decimal("54.9"))

    def test_load_above_the_limit_triggers_no_travel(self):
        for load in (Decimal("30000.01"), Decimal("30001"), Decimal("45000")):
            for speed in self.SEVERE_BAND:
                with self.subTest(speed=speed, load=load):
                    result = wind(speed, load)
                    self.assertEqual(result.level, RiskLevel.NO_TRAVEL)
                    self.assertEqual(result.base_level, RiskLevel.SEVERE)
                    self.assertEqual(result.load_rule_applied, LOAD_RULE_NO_TRAVEL)

    def test_exactly_30000_lb_does_not_trigger_the_rule(self):
        for speed in self.SEVERE_BAND:
            with self.subTest(speed=speed):
                result = wind(speed, Decimal("30000"))
                self.assertEqual(result.level, RiskLevel.SEVERE)
                self.assertEqual(result.load_rule_applied, "")

    def test_load_below_the_limit_does_not_trigger_the_rule(self):
        for load in (Decimal("29999.99"), Decimal("10000"), Decimal("0")):
            result = wind(Decimal("50"), load)
            with self.subTest(load=load):
                self.assertEqual(result.level, RiskLevel.SEVERE)
                self.assertEqual(result.load_rule_applied, "")

    def test_wind_just_below_45_falls_under_the_40000_lb_rule_instead(self):
        # 44.999 mph is High, so the 30,000 lb rule does not apply to it; only
        # the >40,000 lb rule upgrades it, and to Severe rather than No Travel.
        result = wind(Decimal("44.999"), Decimal("50000"))
        self.assertEqual(result.level, RiskLevel.SEVERE)
        self.assertEqual(result.load_rule_applied, LOAD_RULE_SEVERE)

    def test_wind_at_exactly_45_is_covered_by_the_rule(self):
        result = wind(Decimal("45"), Decimal("30001"))
        self.assertEqual(result.level, RiskLevel.NO_TRAVEL)


class VeryHeavyLoadSevereRuleTests(SimpleTestCase):
    """Wind 35-44 mph + load > 40,000 lb -> Severe."""

    HIGH_BAND = (Decimal("35"), Decimal("38"), Decimal("40"), Decimal("44.9"))

    def test_load_above_the_limit_triggers_severe(self):
        for load in (Decimal("40000.01"), Decimal("40001"), Decimal("70000")):
            for speed in self.HIGH_BAND:
                with self.subTest(speed=speed, load=load):
                    result = wind(speed, load)
                    self.assertEqual(result.level, RiskLevel.SEVERE)
                    self.assertEqual(result.base_level, RiskLevel.HIGH)
                    self.assertEqual(result.load_rule_applied, LOAD_RULE_SEVERE)

    def test_exactly_40000_lb_does_not_trigger_the_rule(self):
        for speed in self.HIGH_BAND:
            with self.subTest(speed=speed):
                result = wind(speed, Decimal("40000"))
                self.assertEqual(result.level, RiskLevel.HIGH)
                self.assertEqual(result.load_rule_applied, "")

    def test_30000_lb_load_does_not_upgrade_the_high_band(self):
        result = wind(Decimal("40"), Decimal("30000"))
        self.assertEqual(result.level, RiskLevel.HIGH)
        self.assertEqual(result.load_rule_applied, "")

    def test_30001_lb_load_does_not_upgrade_the_high_band(self):
        # The 30,000 lb rule is scoped to the 45-54 mph band only.
        result = wind(Decimal("40"), Decimal("30001"))
        self.assertEqual(result.level, RiskLevel.HIGH)
        self.assertEqual(result.load_rule_applied, "")


class LoadRuleScopeTests(SimpleTestCase):
    """Load rules only ever raise wind risk in the two documented bands."""

    def test_moderate_and_low_bands_are_unaffected(self):
        cases = (
            (Decimal("34.9"), RiskLevel.MODERATE),
            (Decimal("30"), RiskLevel.MODERATE),
            (Decimal("25"), RiskLevel.MODERATE),
            (Decimal("24.9"), RiskLevel.LOW),
            (Decimal("0"), RiskLevel.LOW),
        )
        for speed, expected in cases:
            with self.subTest(speed=speed):
                result = wind(speed, Decimal("90000"))
                self.assertEqual(result.level, expected)
                self.assertEqual(result.load_rule_applied, "")

    def test_load_never_lowers_a_classification(self):
        for speed in (Decimal("20"), Decimal("30"), Decimal("40"), Decimal("50"), Decimal("60")):
            baseline = wind(speed).level
            adjusted = wind(speed, Decimal("80000")).level
            with self.subTest(speed=speed):
                self.assertGreaterEqual(
                    {
                        RiskLevel.LOW: 0,
                        RiskLevel.MODERATE: 1,
                        RiskLevel.HIGH: 2,
                        RiskLevel.SEVERE: 3,
                        RiskLevel.NO_TRAVEL: 4,
                    }[adjusted],
                    {
                        RiskLevel.LOW: 0,
                        RiskLevel.MODERATE: 1,
                        RiskLevel.HIGH: 2,
                        RiskLevel.SEVERE: 3,
                        RiskLevel.NO_TRAVEL: 4,
                    }[baseline],
                )

    def test_rain_and_snow_take_no_load_argument(self):
        # docs/07 7.3: do not apply the load rules to rain or snow.
        self.assertEqual(list(inspect.signature(classify_rain_rate).parameters), ["rain_inches_per_hour"])
        self.assertEqual(list(inspect.signature(classify_snow_rate).parameters), ["snow_inches_per_hour"])
        self.assertEqual(classify_rain_rate(Decimal("1.5")).level, RiskLevel.NO_TRAVEL)
        self.assertEqual(classify_snow_rate(Decimal("3.5")).level, RiskLevel.NO_TRAVEL)

    def test_load_rule_labels_are_available_for_the_ui(self):
        from risk_engine.services import LOAD_RULE_LABELS

        self.assertIn(LOAD_RULE_NO_TRAVEL, LOAD_RULE_LABELS)
        self.assertIn(LOAD_RULE_SEVERE, LOAD_RULE_LABELS)
        self.assertEqual(
            wind(Decimal("50"), Decimal("30001")).load_rule_label,
            LOAD_RULE_LABELS[LOAD_RULE_NO_TRAVEL],
        )
        self.assertEqual(wind(Decimal("50"), Decimal("1000")).load_rule_label, "")


class MissingOrInvalidLoadTests(SimpleTestCase):
    """An absent load must not fabricate or invalidate a wind classification."""

    def test_missing_load_keeps_the_base_classification(self):
        for speed, expected in (
            (Decimal("50"), RiskLevel.SEVERE),
            (Decimal("40"), RiskLevel.HIGH),
            (Decimal("60"), RiskLevel.NO_TRAVEL),
        ):
            with self.subTest(speed=speed):
                result = wind(speed, None)
                self.assertEqual(result.level, expected)
                self.assertIsNone(result.load_weight_lb)
                self.assertEqual(result.load_rule_applied, "")

    def test_invalid_load_is_ignored_rather_than_turning_wind_unknown(self):
        for load in (Decimal("-1"), Decimal("NaN"), "heavy"):
            with self.subTest(load=load):
                result = wind(Decimal("50"), load)
                self.assertEqual(result.level, RiskLevel.SEVERE)
                self.assertIsNone(result.load_weight_lb)

    def test_unknown_wind_stays_unknown_even_with_a_heavy_load(self):
        result = wind(None, Decimal("50000"))
        self.assertEqual(result.level, RiskLevel.UNKNOWN)
        self.assertEqual(result.base_level, RiskLevel.UNKNOWN)
        self.assertEqual(result.load_rule_applied, "")

    def test_threshold_constants_are_the_documented_weights(self):
        self.assertEqual(HEAVY_LOAD_LB, Decimal("30000"))
        self.assertEqual(VERY_HEAVY_LOAD_LB, Decimal("40000"))


class MissingLoadTransparencyTests(SimpleTestCase):
    """A load-sensitive band evaluated without a load must say so.

    The classification itself stays valid (base band), but the caller is told
    that the docs/07 7.3 rules could not be applied.
    """

    def test_missing_load_is_reported_on_a_load_sensitive_band(self):
        result = wind(Decimal("50"), None)
        self.assertEqual(result.level, RiskLevel.SEVERE)
        self.assertEqual(result.load_reason, REASON_MISSING)
        self.assertTrue(result.load_rules_applicable)
        self.assertEqual(result.warning, WARNING_LOAD_UNAVAILABLE)

    def test_high_band_is_also_load_sensitive(self):
        result = wind(Decimal("40"))
        self.assertEqual(result.level, RiskLevel.HIGH)
        self.assertEqual(result.warning, WARNING_LOAD_UNAVAILABLE)

    def test_no_warning_for_bands_no_load_rule_touches(self):
        for speed, expected in (
            (Decimal("10"), RiskLevel.LOW),
            (Decimal("30"), RiskLevel.MODERATE),
            (Decimal("60"), RiskLevel.NO_TRAVEL),
        ):
            with self.subTest(speed=speed):
                result = wind(speed, None)
                self.assertEqual(result.level, expected)
                self.assertFalse(result.load_rules_applicable)
                self.assertEqual(result.warning, "")

    def test_invalid_load_reports_its_own_reason(self):
        cases = (
            (Decimal("-5000"), REASON_NEGATIVE),
            ("not-a-weight", REASON_INVALID),
        )
        for load, expected_reason in cases:
            with self.subTest(load=load):
                result = wind(Decimal("50"), load)
                self.assertEqual(result.level, RiskLevel.SEVERE)
                self.assertEqual(result.load_reason, expected_reason)
                self.assertEqual(result.warning, WARNING_LOAD_UNAVAILABLE)

    def test_supplied_load_produces_no_warning(self):
        for load in (Decimal("30000"), Decimal("30001"), Decimal("5000")):
            with self.subTest(load=load):
                result = wind(Decimal("50"), load)
                self.assertEqual(result.load_reason, "")
                self.assertEqual(result.warning, "")

    def test_checkpoint_exposes_warnings_for_the_api(self):
        without_load = evaluate_checkpoint(Decimal("50"), Decimal("0"), Decimal("0"))
        self.assertEqual(without_load.warnings, (WARNING_LOAD_UNAVAILABLE,))

        with_load = evaluate_checkpoint(
            Decimal("50"), Decimal("0"), Decimal("0"), Decimal("35000")
        )
        self.assertEqual(with_load.warnings, ())
        self.assertEqual(with_load.combined_level, RiskLevel.NO_TRAVEL)

    def test_warning_does_not_change_combined_risk_or_completeness(self):
        # Missing load is a caveat, not missing weather.
        result = evaluate_checkpoint(Decimal("50"), Decimal("0.2"), Decimal("0"))
        self.assertEqual(result.combined_level, RiskLevel.SEVERE)
        self.assertEqual(result.weather_status, "complete")
        self.assertEqual(result.unknown_conditions, ())
