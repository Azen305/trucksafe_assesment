"""
Trip orchestration: form input -> ranked route options (docs/03 3.3, docs/05 5.1).

This module composes the stages that already exist and adds no domain logic of
its own:

    1. resolve the two places (coordinates or geocoded text),
    2. ask HERE for up to three truck alternatives,
    3. normalise each alternative into geometry + checkpoints + ETAs
       (``route_service.plan_routes``),
    4. fetch each checkpoint's forecast for its *arrival* hour via Open-Meteo
       (docs/06 6.3: never the request-time weather),
    5. hand everything to the risk engine for classification, scoring and
       ranking (``risk_engine`` owns all of it),
    6. persist the plan and serialize the docs/05 contract response.

Failure policy (docs/06 6.5, docs/10 10.4): a forecast that does not reach a
checkpoint's arrival time makes that checkpoint ``unavailable`` and the route
incomplete - it never becomes ``low`` risk. A weather provider that fails
entirely fails the request with ``WEATHER_PROVIDER_UNAVAILABLE``; a plan whose
risk cannot be evaluated at all is not a deliverable plan.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.contrib.gis.geos import Point
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from risk_engine.services import (
    RouteCandidate,
    evaluate_checkpoint,
    quantize_miles as score_quantize_miles,
    quantize_score,
    rank_routes,
    score_route,
)

from weather.models import CheckpointWeather
from weather.services import (
    OpenMeteoProvider,
    WeatherProviderUnavailableError,
    WeatherSample,
)

from ..models import RouteCheckpoint, RouteOption, Trip
from ..enums import CheckpointInterval  # noqa: F401 - documents the contract value
from .checkpoint_service import ALLOWED_INTERVAL_MILES, to_checkpoint_scores
from .contracts import LatLng, ProviderError, ProviderInputError
from .geo import quantize_miles
from .route_service import PlannedRoute, plan_routes

#: Provenance label stored on ``CheckpointWeather.provider`` rows.
WEATHER_PROVIDER_NAME = "open-meteo"


class TripNotFoundError(ProviderError):
    """The referenced trip does not exist (docs/05 5.3)."""

    code = "TRIP_NOT_FOUND"
    http_status = 404


# --------------------------------------------------------------------------
# Request parsing (the only place user input is interpreted)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class PlanRequest:
    """A validated planning request, ready for the provider calls."""

    origin_label: str
    origin: LatLng | None
    destination_label: str
    destination: LatLng | None
    departure_at: datetime
    load_weight_lb: Decimal
    checkpoint_interval_miles: int


def _required_dict(payload: object, label: str) -> dict:
    if not isinstance(payload, dict):
        raise ProviderInputError(f"{label} must be a JSON object")
    return payload


def _parse_place(raw: object, role: str) -> tuple[str, LatLng | None]:
    """``{"label", "latitude", "longitude"}``; coordinates optional.

    Per docs/05 5.1 a UI may send place *text* instead of coordinates, in which
    case the backend resolves it before routing (the geocode step in
    :func:`plan_trip`). A label is always required so the trip can be described
    back to the user even before resolution.
    """
    place = _required_dict(raw, f"{role} place")
    label = place.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ProviderInputError(f"{role} requires a non-empty 'label'")
    latitude = place.get("latitude")
    longitude = place.get("longitude")
    if latitude is None and longitude is None:
        return label.strip(), None
    if latitude is None or longitude is None:
        raise ProviderInputError(
            f"{role} needs both 'latitude' and 'longitude', or neither so the "
            "label can be geocoded"
        )
    try:
        return label.strip(), LatLng(float(latitude), float(longitude))
    except (TypeError, ValueError):
        raise ProviderInputError(
            f"{role} latitude/longitude must be numbers"
        ) from None


def _parse_departure(raw: object) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ProviderInputError("'departure_at' is required (ISO 8601 with timezone)")
    parsed = parse_datetime(raw)
    if parsed is None:
        raise ProviderInputError("'departure_at' is not a valid ISO 8601 timestamp")
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        raise ProviderInputError(
            "'departure_at' must carry a timezone offset; no timezone is assumed"
        )
    return parsed


def _parse_load(raw: object) -> Decimal:
    if raw is None or isinstance(raw, bool) or isinstance(raw, str) and not raw.strip():
        raise ProviderInputError("'load_weight_lb' is required")
    try:
        load = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        raise ProviderInputError("'load_weight_lb' must be a number") from None
    if load <= 0:
        raise ProviderInputError("'load_weight_lb' must be greater than zero")
    return load


def _parse_interval(raw: object) -> int:
    if isinstance(raw, bool):
        raise ProviderInputError("'checkpoint_interval_miles' must be 10, 25 or 50")
    try:
        interval = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ProviderInputError(
            "'checkpoint_interval_miles' must be 10, 25 or 50"
        ) from None
    if interval not in ALLOWED_INTERVAL_MILES:
        raise ProviderInputError(
            "'checkpoint_interval_miles' must be one of "
            f"{', '.join(str(value) for value in ALLOWED_INTERVAL_MILES)}"
        )
    return interval


def parse_plan_request(payload: object) -> PlanRequest:
    """Validate a docs/05 5.1 request body into a :class:`PlanRequest`."""
    body = _required_dict(payload, "the request body")
    origin_label, origin = _parse_place(body.get("origin"), "origin")
    destination_label, destination = _parse_place(body.get("destination"), "destination")
    if origin_label.lower() == destination_label.lower() and origin is not None and destination is not None and origin == destination:
        raise ProviderInputError("origin and destination must be different places")
    return PlanRequest(
        origin_label=origin_label,
        origin=origin,
        destination_label=destination_label,
        destination=destination,
        departure_at=_parse_departure(body.get("departure_at")),
        load_weight_lb=_parse_load(body.get("load_weight_lb")),
        checkpoint_interval_miles=_parse_interval(body.get("checkpoint_interval_miles")),
    )


# --------------------------------------------------------------------------
# Weather seam (module-level so automated tests can substitute the provider).
# The geocoder and router are injected by the caller instead: ``routing.views``
# is the composition root that wires the concrete adapters, so this domain
# module stays independent of the adapter package (ProviderBoundary).
# --------------------------------------------------------------------------


def default_weather_provider() -> OpenMeteoProvider:
    return OpenMeteoProvider()


# --------------------------------------------------------------------------
# Serialization helpers (round only at the API boundary - docs/02 2.6)
# --------------------------------------------------------------------------


def iso_utc(value: datetime) -> str:
    """ISO 8601 UTC with the ``Z`` suffix the contract shows (docs/05 5.5).

    ``datetime.timezone.utc`` is used deliberately: Django 6 removed the old
    ``django.utils.timezone.utc`` alias.
    """
    return value.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z")


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


def _resolve_place(
    label: str, coordinates: LatLng | None, role: str, geocoder
) -> tuple[str, LatLng]:
    """Coordinates win; otherwise the label is geocoded (docs/05 5.1)."""
    if coordinates is not None:
        return label, coordinates
    place = geocoder.geocode(label)  # raises PlaceNotFoundError (404)
    return place.label, LatLng(place.latitude, place.longitude)


def plan_trip(request: PlanRequest, *, geocoder, router, weather=None) -> dict:
    """Run the full pipeline and return the docs/05 5.1 response payload.

    ``geocoder`` and ``router`` are injected by the caller (``routing.views``
    wires the concrete HERE adapters); ``weather`` defaults to the module-level
    :func:`default_weather_provider` seam.
    """
    if weather is None:
        weather = default_weather_provider()

    origin_label, origin = _resolve_place(
        request.origin_label, request.origin, "origin", geocoder
    )
    destination_label, destination = _resolve_place(
        request.destination_label, request.destination, "destination", geocoder
    )

    batch = router.get_route_alternatives(
        origin, destination, request.departure_at
    )
    planned_routes: tuple[PlannedRoute, ...] = plan_routes(
        batch.routes, request.departure_at, request.checkpoint_interval_miles
    )

    samples = _sample_checkpoints(planned_routes, weather)

    trip = Trip.objects.create(
        origin_label=origin_label,
        origin_point=origin_point(origin),
        destination_label=destination_label,
        destination_point=origin_point(destination),
        departure_at=request.departure_at,
        load_weight_lb=request.load_weight_lb,
        checkpoint_interval_miles=request.checkpoint_interval_miles,
    )

    warnings: list[str] = list(batch.warnings())
    builds: list[dict] = []
    candidates: list[RouteCandidate] = []

    for planned, route_samples in zip(planned_routes, samples):
        build = _persist_route(trip, planned, route_samples, request.load_weight_lb)
        candidates.append(
            RouteCandidate(
                route_id=build["route_id"],
                route_index=planned.route_index,
                duration_seconds=planned.duration_seconds,
                metrics=build["metrics"],
            )
        )
        for warning in planned.warnings:
            warnings.append(f"Route {planned.route_index}: {warning}")
        builds.append(build)

    routes_payload = [build["payload"] for build in builds]

    ranking = rank_routes(candidates)
    payload_by_id = {build["route_id"]: build["payload"] for build in builds}
    _apply_ranking(ranking, payload_by_id)

    unavailable = sum(
        1
        for route_samples in samples
        for sample in route_samples
        if sample is None
    )
    if unavailable:
        warnings.append(
            f"Weather forecast coverage did not reach {unavailable} checkpoint(s); "
            "those checkpoints are reported with unavailable risk rather than "
            "invented conditions."
        )

    response = {
        "trip_id": str(trip.id),
        "departure_at": iso_utc(request.departure_at),
        "load_weight_lb": float(request.load_weight_lb),
        "checkpoint_interval_miles": request.checkpoint_interval_miles,
        "recommended_route_id": ranking.recommended_route_id,
        "routes": routes_payload,
        "warnings": warnings,
    }
    if ranking.no_safe_route_reason:
        response["no_safe_route_reason"] = ranking.no_safe_route_reason
    return response


def origin_point(coordinates: LatLng) -> Point:
    """``LatLng`` -> a GEOS point in the models' construction order."""
    return Point(coordinates.longitude, coordinates.latitude, srid=4326)


def _sample_checkpoints(
    planned_routes: tuple[PlannedRoute, ...],
    weather: OpenMeteoProvider,
) -> list[list[WeatherSample | None]]:
    """One aligned weather sample per checkpoint across every route.

    A single provider call covers all routes: the checkpoints' arrival times
    are already known, so batching by location keeps the request count at a
    handful regardless of interval (docs/06 6.2-6.3).
    """
    points = [
        (checkpoint.latitude, checkpoint.longitude, checkpoint.estimated_arrival_at)
        for planned in planned_routes
        for checkpoint in planned.checkpoints
    ]
    try:
        flat = weather.sample_points(points)
    except WeatherProviderUnavailableError:
        # docs/05 5.4's named case: no weather means no evaluated plan.
        raise
    per_route: list[list[WeatherSample | None]] = []
    cursor = 0
    for planned in planned_routes:
        count = len(planned.checkpoints)
        per_route.append(flat[cursor : cursor + count])
        cursor += count
    return per_route


def _persist_route(
    trip, planned: PlannedRoute, samples: list[WeatherSample | None], load_weight_lb: Decimal
) -> dict:
    """Persist one route with its checkpoint risk and build its payload."""
    risks = {
        checkpoint.sequence: evaluate_checkpoint(
            sample.wind_mph if sample else None,
            sample.rain_inches_per_hour if sample else None,
            sample.snow_inches_per_hour if sample else None,
            load_weight_lb,
        )
        for checkpoint, sample in zip(planned.checkpoints, samples)
    }
    metrics = score_route(
        planned.distance_miles,
        to_checkpoint_scores(planned.checkpoints, risks),
    )

    route_row = RouteOption.objects.create(
        trip=trip,
        provider=planned.provider,
        provider_route_id=planned.provider_route_id,
        route_index=planned.route_index,
        geometry=planned.geometry,
        distance_miles=quantize_miles(planned.distance_miles),
        duration_seconds=planned.duration_seconds,
        estimated_arrival_at=planned.estimated_arrival_at,
        arrival_time_method=planned.arrival_time_method,
        contains_no_travel=metrics.contains_no_travel,
        severe_miles=score_quantize_miles(metrics.severe_miles),
        high_miles=score_quantize_miles(metrics.high_miles),
        no_travel_miles=score_quantize_miles(metrics.no_travel_miles),
        unknown_miles=score_quantize_miles(metrics.unknown_miles),
        average_risk_score=quantize_score(metrics.average_risk_score),
        weather_data_complete=metrics.weather_data_complete,
    )

    fetched_at = timezone.now()
    checkpoints_payload: list[dict] = []
    for checkpoint, sample in zip(planned.checkpoints, samples):
        risk = risks[checkpoint.sequence]
        checkpoint_row = RouteCheckpoint.objects.create(
            route_option=route_row,
            sequence=checkpoint.sequence,
            kind=checkpoint.kind,
            point=checkpoint.point,
            distance_from_origin_miles=quantize_miles(
                checkpoint.distance_from_origin_miles
            ),
            estimated_arrival_at=checkpoint.estimated_arrival_at,
            weather_status=risk.weather_status,
            combined_risk_level=str(risk.combined_level),
        )
        CheckpointWeather.objects.create(
            checkpoint=checkpoint_row,
            forecast_for=checkpoint.estimated_arrival_at,
            fetched_at=fetched_at,
            provider=WEATHER_PROVIDER_NAME if sample else "",
            wind_mph=sample.wind_mph if sample else None,
            rain_inches_per_hour=sample.rain_inches_per_hour if sample else None,
            snow_inches_per_hour=sample.snow_inches_per_hour if sample else None,
            wind_risk_level=str(risk.wind.level),
            rain_risk_level=str(risk.rain.level),
            snow_risk_level=str(risk.snow.level),
            load_rule_applied=risk.wind.load_rule_applied,
            raw_provider_payload={
                "provider": WEATHER_PROVIDER_NAME if sample else "",
                "hourly_bucket": iso_utc(sample.time) if sample else None,
            },
        )
        checkpoints_payload.append(
            {
                "id": str(checkpoint_row.id),
                "sequence": checkpoint.sequence,
                "kind": checkpoint.kind,
                "latitude": checkpoint.latitude,
                "longitude": checkpoint.longitude,
                "distance_from_origin_miles": float(
                    quantize_miles(checkpoint.distance_from_origin_miles)
                ),
                "estimated_arrival_at": iso_utc(checkpoint.estimated_arrival_at),
                "weather_status": risk.weather_status,
                "weather": {
                    "wind_mph": _num(sample.wind_mph if sample else None),
                    "rain_inches_per_hour": _num(
                        sample.rain_inches_per_hour if sample else None
                    ),
                    "snow_inches_per_hour": _num(
                        sample.snow_inches_per_hour if sample else None
                    ),
                    "forecast_for": iso_utc(checkpoint.estimated_arrival_at),
                    "fetched_at": iso_utc(fetched_at),
                    "provider": WEATHER_PROVIDER_NAME if sample else None,
                },
                "risk": {
                    "wind": str(risk.wind.level),
                    "rain": str(risk.rain.level),
                    "snow": str(risk.snow.level),
                    "combined": str(risk.combined_level),
                },
                "load_rule_applied": risk.wind.load_rule_applied or None,
                "load_rule_label": risk.wind.load_rule_label or None,
                "warnings": list(risk.warnings),
            }
        )

    payload = {
        "id": str(route_row.id),
        "route_number": planned.route_index,
        "provider": planned.provider,
        "distance_miles": float(quantize_miles(planned.distance_miles)),
        "duration_seconds": planned.duration_seconds,
        "estimated_arrival_at": iso_utc(planned.estimated_arrival_at),
        "geometry": planned.geojson(),
        "risk_summary": {
            "severe_miles": float(score_quantize_miles(metrics.severe_miles)),
            "high_miles": float(score_quantize_miles(metrics.high_miles)),
            "no_travel_miles": float(score_quantize_miles(metrics.no_travel_miles)),
            "unknown_miles": float(score_quantize_miles(metrics.unknown_miles)),
            "average_risk_score": _num(quantize_score(metrics.average_risk_score)),
            "contains_no_travel": metrics.contains_no_travel,
            "weather_data_complete": metrics.weather_data_complete,
        },
        "is_recommended": False,
        "ranking_position": None,
        "ranking_reason": "",
        "checkpoints": checkpoints_payload,
    }
    return {
        "route_id": str(route_row.id),
        "metrics": metrics,
        "payload": payload,
    }


def _apply_ranking(ranking, payload_by_id: dict[str, dict]) -> None:
    """Write the ranking outcome back onto the persisted routes and payloads."""
    for ranked in ranking.ranked_routes:
        RouteOption.objects.filter(id=ranked.route_id).update(
            is_recommended=ranked.is_recommended,
            ranking_position=ranked.ranking_position,
            ranking_reason=ranked.reason,
        )
        payload = payload_by_id.get(ranked.route_id)
        if payload is not None:
            payload["is_recommended"] = ranked.is_recommended
            payload["ranking_position"] = ranked.ranking_position
            payload["ranking_reason"] = ranked.reason
