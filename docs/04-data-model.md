# 4. Proposed Data Model

This is a recommended initial schema. Adjust after inspecting the routing and weather provider response formats. Avoid storing duplicate data without a clear reason.

## 4.1 Core entities

### Trip
Represents one user route-planning request.

Suggested fields:
- `id`: UUID primary key.
- `origin_label`: user-facing origin.
- `origin_point`: GeoDjango `PointField(srid=4326)`.
- `destination_label`: user-facing destination.
- `destination_point`: `PointField(srid=4326)`.
- `departure_at`: timezone-aware datetime.
- `load_weight_lb`: decimal numeric value.
- `checkpoint_interval_miles`: integer; allowed values 10, 25 or 50.
- `created_at`: datetime.

### RouteOption
One route alternative returned by the routing provider.

Suggested fields:
- `id`: UUID primary key.
- `trip`: foreign key to Trip.
- `provider`: provider identifier.
- `provider_route_id`: nullable provider identifier.
- `route_index`: provider alternative index.
- `geometry`: GeoDjango `LineStringField(srid=4326)`.
- `distance_miles`: decimal.
- `duration_seconds`: integer.
- `is_recommended`: boolean.
- `contains_no_travel`: boolean.
- `severe_miles`: decimal.
- `high_miles`: decimal.
- `average_risk_score`: decimal, nullable if incomplete.
- `weather_data_complete`: boolean.

### RouteCheckpoint
A sampled point along a route.

Suggested fields:
- `id`: UUID primary key.
- `route_option`: foreign key to RouteOption.
- `sequence`: integer.
- `point`: `PointField(srid=4326)`.
- `distance_from_origin_miles`: decimal.
- `estimated_arrival_at`: timezone-aware datetime.
- `weather_status`: complete / partial / unavailable.
- `combined_risk_level`: low / moderate / high / severe / no_travel / unknown.

### WeatherObservation / CheckpointWeather
Weather data associated with a checkpoint and forecast time.

Suggested fields:
- `id`: UUID primary key.
- `checkpoint`: foreign key to RouteCheckpoint.
- `forecast_for`: timezone-aware datetime.
- `fetched_at`: timezone-aware datetime.
- `provider`: string.
- `wind_mph`: decimal, nullable.
- `rain_inches_per_hour`: decimal, nullable.
- `snow_inches_per_hour`: decimal, nullable.
- `wind_risk_level`: classification.
- `rain_risk_level`: classification.
- `snow_risk_level`: classification.
- `raw_provider_payload`: optional JSON for diagnostics, with care around storage size and provider terms.

### RouteRiskSummary
May be stored or calculated on demand. If stored, it should be reproducible from checkpoint data.

Suggested fields:
- `route_option`: one-to-one with RouteOption.
- `severe_miles`: decimal.
- `high_miles`: decimal.
- `average_risk_score`: decimal.
- `travel_time_seconds`: integer.
- `contains_no_travel`: boolean.
- `ranking_position`: integer.

## 4.2 Spatial conventions

- Use SRID 4326 for longitude/latitude geometry.
- GeoDjango `Point` coordinates are constructed as `Point(longitude, latitude)`.
- Use `LineStringField` for route geometry and `PointField` for checkpoints.
- Confirm provider geometry coordinate order before converting.
- Store and return coordinates consistently as `[longitude, latitude]` for GeoJSON compatibility.

## 4.3 Persistence decision

For a first implementation, persist a trip and its route/checkpoint results if the product needs history, debugging or repeat viewing. If the brief only needs an immediate calculation and no history, a short-lived calculation response may be sufficient. Make this decision explicit before overengineering persistence.

## 4.4 Constraints and indexes

Recommended:
- Index spatial fields where spatial lookup is used.
- Unique constraint on `(route_option, sequence)`.
- Validate checkpoint interval against 10, 25 and 50.
- Validate positive load weight and positive route distance/duration.
- Use decimal fields or integer base units for thresholds; do not use binary floating-point equality for boundary classification.
