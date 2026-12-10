"""Test helpers that build routing model instances.

Plain functions rather than a fixture library: the objects are small, and an
explicit call site reads better than layered factory configuration.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.gis.geos import LineString, Point
from django.utils import timezone

from routing.enums import CheckpointInterval, CheckpointKind
from routing.models import RouteCheckpoint, RouteOption, Trip

# Roughly the NYC -> Boston corridor used by the docs/05 example.
ORIGIN_LNG, ORIGIN_LAT = -74.0060, 40.7128
DEST_LNG, DEST_LAT = -71.0589, 42.3601


def sample_geometry() -> LineString:
    """A short multi-vertex line so distance interpolation is testable."""
    line = LineString(
        (
            (ORIGIN_LNG, ORIGIN_LAT),
            (-73.5, 41.0),
            (-72.5, 41.7),
            (DEST_LNG, DEST_LAT),
        ),
        srid=4326,
    )
    return line


def make_trip(**overrides) -> Trip:
    defaults = {
        "origin_label": "New York, NY",
        "origin_point": Point(ORIGIN_LNG, ORIGIN_LAT, srid=4326),
        "destination_label": "Boston, MA",
        "destination_point": Point(DEST_LNG, DEST_LAT, srid=4326),
        "departure_at": timezone.now() + timedelta(days=1),
        "load_weight_lb": Decimal("32000.00"),
        "checkpoint_interval_miles": CheckpointInterval.MILES_10,
    }
    defaults.update(overrides)
    return Trip.objects.create(**defaults)


def make_route(trip: Trip | None = None, **overrides) -> RouteOption:
    if trip is None:
        trip = make_trip()
    defaults = {
        "trip": trip,
        "route_index": 1,
        "geometry": sample_geometry(),
        "distance_miles": Decimal("215.400"),
        "duration_seconds": 13200,
        "estimated_arrival_at": timezone.now() + timedelta(hours=4),
        "arrival_time_method": "distance_interpolation",
    }
    defaults.update(overrides)
    return RouteOption.objects.create(**defaults)


def make_checkpoint(route: RouteOption, **overrides) -> RouteCheckpoint:
    defaults = {
        "route_option": route,
        "sequence": 1,
        "kind": CheckpointKind.INTERVAL,
        "point": Point(ORIGIN_LNG, ORIGIN_LAT, srid=4326),
        "distance_from_origin_miles": Decimal("10.000"),
        "estimated_arrival_at": timezone.now() + timedelta(minutes=20),
    }
    defaults.update(overrides)
    return RouteCheckpoint.objects.create(**defaults)
