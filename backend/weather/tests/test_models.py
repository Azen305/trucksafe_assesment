"""
Stage 1 tests for checkpoint forecast storage.

The important behaviours are the ones the risk rules depend on: a missing value
stays missing (never zero), one row exists per checkpoint/arrival instant, and
values are non-negative and timezone-aware (docs/04 4.1, docs/06 6.4).
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.db import transaction
from django.db.utils import IntegrityError
from django.test import TestCase
from django.utils import timezone

from routing.enums import RiskLevel
from routing.tests.factories import make_checkpoint, make_route
from weather.models import CheckpointWeather

from .factories import make_weather


class CheckpointWeatherModelTests(TestCase):
    def test_uuid_primary_key_is_assigned_before_save(self) -> None:
        checkpoint = make_checkpoint(make_route())
        weather = CheckpointWeather(
            checkpoint=checkpoint,
            forecast_for=checkpoint.estimated_arrival_at,
            fetched_at=timezone.now(),
        )
        self.assertIsNotNone(weather.id)

    def test_missing_values_stay_null_instead_of_zero(self) -> None:
        """docs/06 6.4: null must not become 0, which would read as low risk."""
        weather = make_weather(
            wind_mph=None,
            rain_inches_per_hour=None,
            snow_inches_per_hour=None,
        )
        reloaded = CheckpointWeather.objects.get(pk=weather.pk)
        self.assertIsNone(reloaded.wind_mph)
        self.assertIsNone(reloaded.rain_inches_per_hour)
        self.assertIsNone(reloaded.snow_inches_per_hour)

    def test_zero_is_preserved_as_a_real_measurement(self) -> None:
        weather = make_weather(
            wind_mph=Decimal("0"),
            rain_inches_per_hour=Decimal("0"),
            snow_inches_per_hour=Decimal("0"),
        )
        reloaded = CheckpointWeather.objects.get(pk=weather.pk)
        self.assertEqual(reloaded.wind_mph, Decimal("0"))
        self.assertFalse(reloaded.has_missing_condition)

    def test_has_missing_condition_covers_every_required_value(self) -> None:
        cases = {
            "complete": {
                "kwargs": {},
                "expected": False,
            },
            "wind_missing": {
                "kwargs": {"wind_mph": None},
                "expected": True,
            },
            "rain_missing": {
                "kwargs": {"rain_inches_per_hour": None},
                "expected": True,
            },
            "snow_missing": {
                "kwargs": {"snow_inches_per_hour": None},
                "expected": True,
            },
        }
        for name, case in cases.items():
            with self.subTest(case=name):
                # Each case needs its own checkpoint: two weather rows may not
                # share a checkpoint/forecast instant.
                weather = make_weather(**case["kwargs"])
                self.assertEqual(weather.has_missing_condition, case["expected"])

    def test_risk_levels_default_to_unknown(self) -> None:
        weather = make_weather()
        self.assertEqual(weather.wind_risk_level, RiskLevel.UNKNOWN)
        self.assertEqual(weather.rain_risk_level, RiskLevel.UNKNOWN)
        self.assertEqual(weather.snow_risk_level, RiskLevel.UNKNOWN)

    def test_load_rule_flag_defaults_to_empty(self) -> None:
        self.assertEqual(make_weather().load_rule_applied, "")

    def test_negative_values_are_rejected_at_database_level(self) -> None:
        for field in ("wind_mph", "rain_inches_per_hour", "snow_inches_per_hour"):
            with self.subTest(field=field):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_weather(**{field: Decimal("-0.001")})

    def test_forecast_instant_is_unique_per_checkpoint(self) -> None:
        checkpoint = make_checkpoint(make_route())
        arrival = checkpoint.estimated_arrival_at.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
        make_weather(checkpoint, forecast_for=arrival)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_weather(checkpoint, forecast_for=arrival)

    def test_multiple_forecast_instants_can_be_stored_per_checkpoint(self) -> None:
        """Arrival-time weather and later offsets must not overwrite each other."""
        checkpoint = make_checkpoint(make_route())
        base = checkpoint.estimated_arrival_at.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
        make_weather(checkpoint, forecast_for=base)
        make_weather(checkpoint, forecast_for=base + timedelta(hours=1))
        self.assertEqual(
            CheckpointWeather.objects.filter(checkpoint=checkpoint).count(),
            2,
        )

    def test_lookup_by_exact_arrival_instant(self) -> None:
        arrival = datetime(2026, 12, 10, 14, 0, tzinfo=dt_timezone.utc)
        checkpoint = make_checkpoint(
            make_route(),
            estimated_arrival_at=datetime(2026, 12, 10, 14, 20, tzinfo=dt_timezone.utc),
        )
        weather = make_weather(checkpoint, forecast_for=arrival)
        found = CheckpointWeather.objects.filter(
            checkpoint=checkpoint,
            forecast_for=arrival,
        ).first()
        self.assertEqual(found.pk, weather.pk)

    def test_timestamps_round_trip_as_utc(self) -> None:
        """docs/02 2.6: store timestamps in UTC, keep them timezone-aware."""
        checkpoint = make_checkpoint(make_route())
        eastern = dt_timezone(timedelta(hours=-5))
        arrival = datetime(2026, 12, 10, 9, 0, tzinfo=eastern)
        weather = make_weather(
            checkpoint,
            forecast_for=arrival,
            fetched_at=datetime(2026, 12, 9, 12, 0, tzinfo=eastern),
        )
        reloaded = CheckpointWeather.objects.get(pk=weather.pk)

        self.assertEqual(reloaded.forecast_for.utcoffset(), timedelta(0))
        self.assertEqual(reloaded.forecast_for, arrival)
        self.assertEqual(
            reloaded.forecast_for.astimezone(eastern),
            arrival,
        )
        self.assertEqual(reloaded.fetched_at.utcoffset(), timedelta(0))

    def test_small_precipitation_rates_keep_precision(self) -> None:
        """Rain/snow are rates; 4 dp must survive the round trip."""
        weather = make_weather(
            rain_inches_per_hour=Decimal("0.0987"),
            snow_inches_per_hour=Decimal("0.4012"),
        )
        reloaded = CheckpointWeather.objects.get(pk=weather.pk)
        self.assertEqual(reloaded.rain_inches_per_hour, Decimal("0.0987"))
        self.assertEqual(reloaded.snow_inches_per_hour, Decimal("0.4012"))

    def test_raw_payload_round_trips_as_json(self) -> None:
        weather = make_weather(
            raw_provider_payload={"hourly": {"time": ["2026-12-10T14:00"]}},
        )
        reloaded = CheckpointWeather.objects.get(pk=weather.pk)
        self.assertEqual(
            reloaded.raw_provider_payload,
            {"hourly": {"time": ["2026-12-10T14:00"]}},
        )

    def test_null_raw_payload_is_allowed(self) -> None:
        weather = make_weather(raw_provider_payload=None)
        self.assertIsNone(CheckpointWeather.objects.get(pk=weather.pk).raw_provider_payload)

    def test_reverse_accessor_from_checkpoint(self) -> None:
        checkpoint = make_checkpoint(make_route())
        weather = make_weather(checkpoint)
        self.assertEqual(list(checkpoint.weather.all()), [weather])

    def test_deleting_the_trip_removes_weather_rows(self) -> None:
        route = make_route()
        checkpoint = make_checkpoint(route)
        weather = make_weather(checkpoint)
        route.trip.delete()
        self.assertFalse(CheckpointWeather.objects.filter(pk=weather.pk).exists())
