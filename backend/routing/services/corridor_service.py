"""
Forecast corridor: the heatmap slice for one departure-relative offset
(docs/05 5.3, docs/06 6.6, docs/08 8.6).

The slider offset is interpreted strictly as *hours after the trip's departure*,
so the corridor is the provider forecast for ``departure_at + offset_hours`` at
points spaced along the selected route's geometry - provider values tied to
real coordinates, never a decorative gradient (docs/06 6.6).

Corridor samples are computed live and are deliberately not persisted; only
arrival-time weather lives in the database (see ``weather/models.py``). Points
beyond the provider's forecast horizon are reported with ``unknown`` level and
a null value, and the incompleteness is surfaced in the response.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from risk_engine.services import (
    classify_rain_rate,
    classify_snow_rate,
    classify_wind_speed,
    evaluate_checkpoint,
)

from .contracts import ProviderInputError
from .geo import GeometryProfile, coordinate_at_miles, measure_geometry
from ..models import RouteOption, Trip
from weather.services import OpenMeteoProvider, WeatherSample

#: Corridor resolution. Dense enough to trace the highway geometry on the
#: heatmap; sparse enough that one provider batch covers a cross-country trip.
CORRIDOR_SAMPLE_MILES = Decimal("10")

#: docs/05 5.3: the slider spans 0 through 48 hours.
MIN_OFFSET_HOURS = 0
MAX_OFFSET_HOURS = 48

#: docs/08 8.6: the layer selector's variables.
FORECAST_VARIABLES = ("wind", "rain", "snow", "combined")

VARIABLE_UNITS: dict[str, str | None] = {
    "wind": "mph",
    "rain": "in/hr",
    "snow": "in/hr",
    "combined": None,
}


def default_weather_provider() -> OpenMeteoProvider:
    """Module-level seam so automated tests can substitute the provider."""
    return OpenMeteoProvider()


def _parse_offset(raw: object) -> int:
    if isinstance(raw, bool):
        raise ProviderInputError("'offset_hours' must be an integer from 0 through 48")
    try:
        offset = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ProviderInputError(
            "'offset_hours' must be an integer from 0 through 48"
        ) from None
    if not MIN_OFFSET_HOURS <= offset <= MAX_OFFSET_HOURS:
        raise ProviderInputError(
            f"'offset_hours' must be between {MIN_OFFSET_HOURS} and "
            f"{MAX_OFFSET_HOURS}, got {offset}"
        )
    return offset


def _parse_variable(raw: object) -> str:
    variable = str(raw or "").strip() or "wind"
    if variable not in FORECAST_VARIABLES:
        raise ProviderInputError(
            "'variable' must be one of: " + ", ".join(FORECAST_VARIABLES)
        )
    return variable


def _select_route(trip: Trip, route_id: str | None) -> RouteOption:
    """The requested route, else the recommended one, else the first."""
    if route_id:
        route = RouteOption.objects.filter(id=route_id, trip=trip).first()
        if route is None:
            raise ProviderInputError(
                "route_id does not match any route of this trip"
            )
        return route
    route = (
        RouteOption.objects.filter(trip=trip, is_recommended=True).first()
        or RouteOption.objects.filter(trip=trip).order_by("route_index").first()
    )
    if route is None:
        raise ProviderInputError("this trip has no persisted routes to build a corridor from")
    return route


def _corridor_coordinates(profile: GeometryProfile) -> list[tuple[float, float, Decimal]]:
    """``(lng, lat, distance_from_origin_miles)`` samples along the line."""
    coordinates: list[tuple[float, float, Decimal]] = []
    step = CORRIDOR_SAMPLE_MILES
    total = profile.total_miles
    miles = Decimal("0")
    while miles < total:
        longitude, latitude = coordinate_at_miles(profile, miles)
        coordinates.append((longitude, latitude, miles))
        miles += step
    if coordinates and coordinates[-1][2] != total:
        longitude, latitude = coordinate_at_miles(profile, total)
        coordinates.append((longitude, latitude, total))
    return coordinates


def _point_payload(
    variable: str,
    sample: WeatherSample | None,
    latitude: float,
    longitude: float,
    distance_miles: Decimal,
    load_weight_lb: Decimal,
) -> dict:
    """One heatmap point: provider value plus its classification."""
    if sample is None:
        return {
            "latitude": latitude,
            "longitude": longitude,
            "distance_from_origin_miles": float(distance_miles),
            "value": None,
            "unit": VARIABLE_UNITS[variable],
            "level": "unknown",
        }

    if variable == "wind":
        classification = classify_wind_speed(sample.wind_mph, load_weight_lb)
        value = sample.wind_mph
        level = classification.level
    elif variable == "rain":
        classification = classify_rain_rate(sample.rain_inches_per_hour)
        value = sample.rain_inches_per_hour
        level = classification.level
    elif variable == "snow":
        classification = classify_snow_rate(sample.snow_inches_per_hour)
        value = sample.snow_inches_per_hour
        level = classification.level
    else:  # combined
        combined = evaluate_checkpoint(
            sample.wind_mph,
            sample.rain_inches_per_hour,
            sample.snow_inches_per_hour,
            load_weight_lb,
        )
        value = None
        level = combined.combined_level

    return {
        "latitude": latitude,
        "longitude": longitude,
        "distance_from_origin_miles": float(distance_miles),
        "value": None if value is None else float(value),
        "unit": VARIABLE_UNITS[variable],
        "level": str(level),
    }


def build_forecast_corridor(
    *,
    trip_id,
    offset_hours: object,
    route_id: str | None = None,
    variable: object = "wind",
) -> dict:
    """The docs/05 5.3 response payload for one heatmap slice."""
    offset = _parse_offset(offset_hours)
    variable_name = _parse_variable(variable)

    trip = Trip.objects.filter(id=trip_id).first()
    if trip is None:
        from .trip_service import TripNotFoundError

        raise TripNotFoundError(
            "no trip exists with that trip_id",
            details={"trip_id": str(trip_id)},
        )
    route = _select_route(trip, route_id)

    profile = measure_geometry(route.geometry)
    corridor = _corridor_coordinates(profile)
    when = trip.departure_at + timedelta(hours=offset)

    weather = default_weather_provider()
    # A corridor the provider could not answer at all propagates as
    # ``WEATHER_PROVIDER_UNAVAILABLE``: an empty-looking heatmap would read as
    # "all clear", which is exactly the docs/10 10.4 failure mode.
    samples = weather.sample_points(
        [(longitude, latitude, when) for longitude, latitude, _ in corridor]
    )

    points = [
        _point_payload(
            variable_name,
            sample,
            latitude,
            longitude,
            distance_miles,
            trip.load_weight_lb,
        )
        for (longitude, latitude, distance_miles), sample in zip(corridor, samples)
    ]

    missing = sum(1 for sample in samples if sample is None)
    warnings: list[str] = []
    if missing:
        warnings.append(
            f"The forecast horizon does not reach {missing} corridor point(s) at "
            f"+{offset}h; those points are reported as unknown rather than "
            "invented conditions."
        )

    return {
        "trip_id": str(trip.id),
        "offset_hours": offset,
        "variable": variable_name,
        "route_id": str(route.id),
        "points": points,
        "weather_data_complete": missing == 0 and bool(points),
        "warnings": warnings,
    }
