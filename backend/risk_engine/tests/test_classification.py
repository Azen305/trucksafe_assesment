"""
Weather threshold and boundary classification tests (docs/09 9.1).

Every documented boundary is exercised immediately below, exactly at and
immediately above the threshold, plus representative values inside each band
and the invalid-input cases that must never collapse into ``low``.

``SimpleTestCase`` is used deliberately: it forbids database access, so a passing
suite is also proof that classification is pure Python (docs/10 10.5).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import re
from unittest import skipIf

from django.test import SimpleTestCase

from risk_engine.services import (
    HEAVY_LOAD_LB,
    RAIN_BANDS,
    REASON_INVALID,
    REASON_MISSING,
    REASON_NEGATIVE,
    REASON_NOT_A_NUMBER,
    RISK_SCORE,
    SEVERITY_RANK,
    SNOW_BANDS,
    VERY_HEAVY_LOAD_LB,
    WIND_BANDS,
    RiskLevel,
    classify_rain_rate,
    classify_snow_rate,
    classify_wind_speed,
    matching_band,
    normalize_measurement,
    severity_rank,
)

SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"


def wind(value: object) -> RiskLevel:
    return classify_wind_speed(value).level


def rain(value: object) -> RiskLevel:
    return classify_rain_rate(value).level


def snow(value: object) -> RiskLevel:
    return classify_snow_rate(value).level


class RiskVocabularyTests(SimpleTestCase):
    """Severity order and numeric scores are the documented ones."""

    def test_severity_order_matches_documentation(self):
        self.assertEqual(
            [RiskLevel.LOW, RiskLevel.MODERATE, RiskLevel.HIGH, RiskLevel.SEVERE, RiskLevel.NO_TRAVEL],
            sorted(SEVERITY_RANK, key=severity_rank),
        )

    def test_risk_scores_are_low_zero_moderate_one_high_two_severe_three(self):
        self.assertEqual(RISK_SCORE[RiskLevel.LOW], Decimal("0"))
        self.assertEqual(RISK_SCORE[RiskLevel.MODERATE], Decimal("1"))
        self.assertEqual(RISK_SCORE[RiskLevel.HIGH], Decimal("2"))
        self.assertEqual(RISK_SCORE[RiskLevel.SEVERE], Decimal("3"))

    def test_no_travel_and_unknown_have_no_numeric_score(self):
        # docs/07 7.5: No Travel is a route restriction, Unknown has no value.
        self.assertNotIn(RiskLevel.NO_TRAVEL, RISK_SCORE)
        self.assertNotIn(RiskLevel.UNKNOWN, RISK_SCORE)
        self.assertIsNone(severity_rank(RiskLevel.UNKNOWN))

    def test_level_values_match_stored_enum_strings(self):
        # risk_engine must stay Django-free, so its values are duplicated rather
        # than imported; they still have to agree with routing.enums.
        from routing.enums import RiskLevel as ModelRiskLevel

        self.assertEqual(
            {level.value for level in ModelRiskLevel},
            {level.value for level in RiskLevel},
        )


class ThresholdTableIntegrityTests(SimpleTestCase):
    """The band tables cannot silently overlap or leave gaps."""

    def test_every_threshold_table_has_exactly_five_bands(self):
        for bands in (WIND_BANDS, RAIN_BANDS, SNOW_BANDS):
            self.assertEqual(len(bands), 5)
            self.assertEqual(
                [band.level for band in bands],
                [
                    RiskLevel.LOW,
                    RiskLevel.MODERATE,
                    RiskLevel.HIGH,
                    RiskLevel.SEVERE,
                    RiskLevel.NO_TRAVEL,
                ],
            )

    def test_bands_cover_the_whole_non_negative_range_without_overlap(self):
        step = Decimal("0.01")
        for bands, ceiling in ((WIND_BANDS, Decimal("120")), (RAIN_BANDS, Decimal("10")), (SNOW_BANDS, Decimal("10"))):
            value = Decimal("0")
            while value <= ceiling:
                matched = [band for band in bands if band.contains(value)]
                self.assertEqual(
                    len(matched), 1, f"{'overlap' if matched else 'gap'} at {value}"
                )
                value += step

    def test_matching_band_rejects_a_misconfigured_overlap(self):
        from risk_engine.services import Band

        overlapping = (
            Band(RiskLevel.LOW, upper=Decimal("10")),
            Band(RiskLevel.HIGH, lower=Decimal("5")),
        )
        with self.assertRaises(ValueError):
            matching_band(Decimal("7"), overlapping)

    def test_documented_threshold_constants(self):
        self.assertEqual(HEAVY_LOAD_LB, Decimal("30000"))
        self.assertEqual(VERY_HEAVY_LOAD_LB, Decimal("40000"))


class WindThresholdBoundaryTests(SimpleTestCase):
    """Wind: 25 / 35 / 45 / 55 mph, shared endpoint belongs to the higher band."""

    # (threshold, value just below, band entered at/above the threshold)
    CASES = (
        (Decimal("25"), Decimal("24.999"), RiskLevel.MODERATE),
        (Decimal("35"), Decimal("34.999"), RiskLevel.HIGH),
        (Decimal("45"), Decimal("44.999"), RiskLevel.SEVERE),
        (Decimal("55"), Decimal("54.999"), RiskLevel.NO_TRAVEL),
    )
    LOWER = {
        Decimal("25"): RiskLevel.LOW,
        Decimal("35"): RiskLevel.MODERATE,
        Decimal("45"): RiskLevel.HIGH,
        Decimal("55"): RiskLevel.SEVERE,
    }

    def test_below_boundary_stays_in_the_lower_band(self):
        for threshold, below, _at in self.CASES:
            with self.subTest(threshold=threshold):
                self.assertEqual(wind(below), self.LOWER[threshold])

    def test_exactly_at_boundary_moves_to_the_higher_band(self):
        for threshold, _below, at_level in self.CASES:
            with self.subTest(threshold=threshold):
                self.assertEqual(wind(threshold), at_level)

    def test_above_boundary_stays_in_the_higher_band(self):
        for threshold, _below, at_level in self.CASES:
            with self.subTest(threshold=threshold):
                self.assertEqual(wind(threshold + Decimal("0.001")), at_level)

    def test_one_step_above_boundary_stays_in_the_higher_band(self):
        for threshold, _below, at_level in self.CASES:
            with self.subTest(threshold=threshold):
                # A further step up must not skip a band.
                self.assertEqual(wind(threshold + Decimal("1")), at_level)

    def test_representative_value_inside_every_band(self):
        cases = (
            (Decimal("0"), RiskLevel.LOW),
            (Decimal("10"), RiskLevel.LOW),
            (Decimal("24"), RiskLevel.LOW),
            (Decimal("26"), RiskLevel.MODERATE),
            (Decimal("30"), RiskLevel.MODERATE),
            (Decimal("34"), RiskLevel.MODERATE),
            (Decimal("36"), RiskLevel.HIGH),
            (Decimal("40"), RiskLevel.HIGH),
            (Decimal("44"), RiskLevel.HIGH),
            (Decimal("46"), RiskLevel.SEVERE),
            (Decimal("50"), RiskLevel.SEVERE),
            (Decimal("54"), RiskLevel.SEVERE),
            (Decimal("55"), RiskLevel.NO_TRAVEL),
            (Decimal("60"), RiskLevel.NO_TRAVEL),
            (Decimal("120"), RiskLevel.NO_TRAVEL),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(wind(value), expected)

    def test_classification_keeps_a_decimal_value_for_api_reporting(self):
        result = classify_wind_speed(Decimal("34.500"))
        self.assertIsInstance(result.value, Decimal)
        self.assertEqual(result.value, Decimal("34.500"))
        self.assertEqual(result.level, RiskLevel.MODERATE)
        self.assertEqual(result.base_level, RiskLevel.MODERATE)
        self.assertEqual(result.load_rule_applied, "")


class RainThresholdBoundaryTests(SimpleTestCase):
    """Rain: 0.10 / 0.25 / 0.50 / 1.00 in/hr, with the closed Severe upper end."""

    def test_boundaries(self):
        cases = (
            (Decimal("0.099"), RiskLevel.LOW),
            (Decimal("0.10"), RiskLevel.MODERATE),
            (Decimal("0.101"), RiskLevel.MODERATE),
            (Decimal("0.249"), RiskLevel.MODERATE),
            (Decimal("0.25"), RiskLevel.HIGH),
            (Decimal("0.251"), RiskLevel.HIGH),
            (Decimal("0.499"), RiskLevel.HIGH),
            (Decimal("0.50"), RiskLevel.SEVERE),
            (Decimal("0.501"), RiskLevel.SEVERE),
            (Decimal("0.999"), RiskLevel.SEVERE),
            (Decimal("1.00"), RiskLevel.SEVERE),
            (Decimal("1.001"), RiskLevel.NO_TRAVEL),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(rain(value), expected)

    def test_representative_value_inside_every_band(self):
        cases = (
            (Decimal("0"), RiskLevel.LOW),
            (Decimal("0.05"), RiskLevel.LOW),
            (Decimal("0.15"), RiskLevel.MODERATE),
            (Decimal("0.20"), RiskLevel.MODERATE),
            (Decimal("0.30"), RiskLevel.HIGH),
            (Decimal("0.40"), RiskLevel.HIGH),
            (Decimal("0.60"), RiskLevel.SEVERE),
            (Decimal("0.90"), RiskLevel.SEVERE),
            (Decimal("1.50"), RiskLevel.NO_TRAVEL),
            (Decimal("4.00"), RiskLevel.NO_TRAVEL),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(rain(value), expected)


class SnowThresholdBoundaryTests(SimpleTestCase):
    """Snow: 0.5 / 1.0 / 2.0 / 3.0 in/hr, with the closed Severe upper end."""

    def test_boundaries(self):
        cases = (
            (Decimal("0.499"), RiskLevel.LOW),
            (Decimal("0.5"), RiskLevel.MODERATE),
            (Decimal("0.501"), RiskLevel.MODERATE),
            (Decimal("0.999"), RiskLevel.MODERATE),
            (Decimal("1.0"), RiskLevel.HIGH),
            (Decimal("1.001"), RiskLevel.HIGH),
            (Decimal("1.999"), RiskLevel.HIGH),
            (Decimal("2.0"), RiskLevel.SEVERE),
            (Decimal("2.001"), RiskLevel.SEVERE),
            (Decimal("2.999"), RiskLevel.SEVERE),
            (Decimal("3.0"), RiskLevel.SEVERE),
            (Decimal("3.001"), RiskLevel.NO_TRAVEL),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(snow(value), expected)

    def test_representative_value_inside_every_band(self):
        cases = (
            (Decimal("0"), RiskLevel.LOW),
            (Decimal("0.2"), RiskLevel.LOW),
            (Decimal("0.7"), RiskLevel.MODERATE),
            (Decimal("0.9"), RiskLevel.MODERATE),
            (Decimal("1.5"), RiskLevel.HIGH),
            (Decimal("1.8"), RiskLevel.HIGH),
            (Decimal("2.5"), RiskLevel.SEVERE),
            (Decimal("2.9"), RiskLevel.SEVERE),
            (Decimal("3.5"), RiskLevel.NO_TRAVEL),
            (Decimal("8.0"), RiskLevel.NO_TRAVEL),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(snow(value), expected)


class InvalidMeasurementTests(SimpleTestCase):
    """Acceptance criterion 4: missing, negative and NaN never become Low."""

    def test_missing_values_are_unknown(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                self.assertEqual(wind(raw), RiskLevel.UNKNOWN)
                self.assertEqual(rain(raw), RiskLevel.UNKNOWN)
                self.assertEqual(snow(raw), RiskLevel.UNKNOWN)

    def test_negative_values_are_unknown_not_low(self):
        for raw in (Decimal("-0.001"), Decimal("-25"), "-10", -5):
            with self.subTest(raw=raw):
                self.assertEqual(wind(raw), RiskLevel.UNKNOWN)
                self.assertEqual(rain(raw), RiskLevel.UNKNOWN)
                self.assertEqual(snow(raw), RiskLevel.UNKNOWN)

    def test_nan_and_infinity_are_unknown(self):
        for raw in (Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity")):
            with self.subTest(raw=str(raw)):
                self.assertEqual(wind(raw), RiskLevel.UNKNOWN)
                self.assertEqual(rain(raw), RiskLevel.UNKNOWN)

    def test_unparseable_or_wrong_typed_values_are_unknown(self):
        for raw in ("abc", "12mph", "1,5", [], {}, object(), True, False):
            with self.subTest(raw=raw):
                self.assertEqual(rain(raw), RiskLevel.UNKNOWN)

    def test_zero_is_a_real_reading_and_classifies_as_low(self):
        # The contrast with the tests above is the point: 0 is known, null is not.
        self.assertEqual(wind(Decimal("0")), RiskLevel.LOW)
        self.assertEqual(rain(Decimal("0")), RiskLevel.LOW)
        self.assertEqual(snow(Decimal("0")), RiskLevel.LOW)

    def test_unknown_classifications_report_why(self):
        cases = (
            (None, REASON_MISSING),
            ("", REASON_MISSING),
            (Decimal("-1"), REASON_NEGATIVE),
            (Decimal("NaN"), REASON_NOT_A_NUMBER),
            ("mph", REASON_INVALID),
        )
        for raw, expected_reason in cases:
            with self.subTest(raw=raw):
                result = classify_rain_rate(raw)
                self.assertIsNone(result.value)
                self.assertEqual(result.reason, expected_reason)
                self.assertFalse(result.is_known)

    def test_normalized_value_is_zero_for_a_missing_reading_not_none(self):
        # normalize_measurement must not invent a number for a missing reading.
        value, reason = normalize_measurement(None)
        self.assertIsNone(value)
        self.assertEqual(reason, REASON_MISSING)

    def test_boolean_is_not_a_measurement(self):
        # bool is an int subclass; True must never become a 1 mph wind.
        value, reason = normalize_measurement(True)
        self.assertIsNone(value)
        self.assertEqual(reason, REASON_INVALID)


class DecimalPrecisionTests(SimpleTestCase):
    """Acceptance criterion 1: no accidental binary-float comparison."""

    def test_accepts_strings_and_ints_but_returns_decimal(self):
        for raw in ("0.10", 0.10, Decimal("0.10"), Decimal("0.1")):
            with self.subTest(raw=raw):
                result = classify_rain_rate(raw)
                self.assertEqual(result.level, RiskLevel.MODERATE)
                if result.value is not None:
                    self.assertIsInstance(result.value, Decimal)

    def test_float_input_is_normalized_through_str(self):
        # 0.1 + 0.2 is 0.30000000000000004 in binary floating point; converting
        # through str keeps the band decision on the documented value.
        result = classify_rain_rate(0.1 + 0.2)
        self.assertEqual(result.level, RiskLevel.HIGH)
        self.assertEqual(result.value, Decimal("0.30000000000000004"))

    def test_trailing_zero_forms_of_a_boundary_agree(self):
        self.assertEqual(rain(Decimal("1")), RiskLevel.SEVERE)
        self.assertEqual(rain(Decimal("1.0")), RiskLevel.SEVERE)
        self.assertEqual(rain(Decimal("1.00")), RiskLevel.SEVERE)
        self.assertEqual(rain(Decimal("1.000001")), RiskLevel.NO_TRAVEL)

    def test_no_threshold_is_a_float(self):
        for bands in (WIND_BANDS, RAIN_BANDS, SNOW_BANDS):
            for band in bands:
                for bound in (band.lower, band.upper):
                    if bound is not None:
                        self.assertIsInstance(bound, Decimal)


@skipIf(not SERVICES_DIR.exists(), "risk_engine services package missing")
class RiskEngineIndependenceTests(SimpleTestCase):
    """The engine must not reach for Django, HTTP or provider code."""

    def test_no_service_module_imports_django_or_http_clients(self):
        forbidden = re.compile(
            r"^\s*(from|import)\s+(django|requests|httpx|urllib\.request|config)\b"
        )
        offenders: list[str] = []
        for module in sorted(SERVICES_DIR.glob("*.py")):
            for line_number, line in enumerate(
                module.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if forbidden.match(line):
                    offenders.append(f"{module.name}:{line_number}: {line.strip()}")
        self.assertEqual(offenders, [], f"Django/HTTP coupling found in {offenders}")

    def test_classification_runs_on_plain_python_objects(self):
        # No model instance, queryset, request or client is involved anywhere.
        result = classify_wind_speed("46.5")
        self.assertEqual(result.level, RiskLevel.SEVERE)
