# 5. API Contract

The API is a proposed contract for the React client. Keep request and response shapes stable and document changes.

Base path recommendation: `/api/v1/`.

## 5.1 Generate route options

`POST /api/v1/trips/plan/`

Request:

```json
{
  "origin": {
    "label": "Example origin",
    "latitude": 40.7128,
    "longitude": -74.0060
  },
  "destination": {
    "label": "Example destination",
    "latitude": 42.3601,
    "longitude": -71.0589
  },
  "departure_at": "2026-12-10T08:00:00-05:00",
  "load_weight_lb": 32000,
  "checkpoint_interval_miles": 10
}
```

The coordinates above are illustrative only. A UI may send place text instead, but the backend must resolve it before routing.

Response shape (illustrative; values must come from providers/calculations):

```json
{
  "trip_id": "uuid",
  "departure_at": "2026-12-10T13:00:00Z",
  "load_weight_lb": 32000,
  "checkpoint_interval_miles": 10,
  "recommended_route_id": "route-uuid",
  "routes": [
    {
      "id": "route-uuid",
      "route_number": 1,
      "distance_miles": 215.4,
      "duration_seconds": 13200,
      "estimated_arrival_at": "2026-12-10T16:40:00Z",
      "geometry": {
        "type": "LineString",
        "coordinates": [[-74.0060, 40.7128], [-73.9, 41.0]]
      },
      "risk_summary": {
        "severe_miles": 0,
        "high_miles": 5.2,
        "average_risk_score": 0.35,
        "contains_no_travel": false,
        "weather_data_complete": true
      },
      "checkpoints": [
        {
          "sequence": 1,
          "latitude": 40.8,
          "longitude": -73.95,
          "distance_from_origin_miles": 10,
          "estimated_arrival_at": "2026-12-10T08:20:00Z",
          "weather": {
            "wind_mph": 22,
            "rain_inches_per_hour": 0,
            "snow_inches_per_hour": 0
          },
          "risk": {
            "wind": "low",
            "rain": "low",
            "snow": "low",
            "combined": "low"
          }
        }
      ]
    }
  ],
  "warnings": []
}
```

This sample is a schema illustration, not real route or weather data. The implementation must not hardcode sample values.

## 5.2 Geocoding / place search

If the frontend uses address autocomplete, expose a backend endpoint such as:

`GET /api/v1/places/search/?q=...`

Return normalized place suggestions with label, latitude, longitude and provider metadata needed for selection. Keep API keys protected where required.

## 5.3 Forecast corridor endpoint

If heatmap forecast data is too large to include in the planning response, expose:

`GET /api/v1/trips/{trip_id}/forecast-corridor/?offset_hours=0`

- `offset_hours` must be from 0 through 48.
- Response should include georeferenced forecast values or heatmap-ready points/segments for the selected offset.
- The selected offset must be interpreted relative to the trip departure time unless product requirements are clarified otherwise.
- Do not fabricate data outside provider forecast coverage.

## 5.4 Error response

Use a consistent structure:

```json
{
  "error": {
    "code": "WEATHER_PROVIDER_UNAVAILABLE",
    "message": "Weather data could not be retrieved for this trip.",
    "details": {}
  }
}
```

Use appropriate HTTP status codes (400 validation, 404 not found, 429 rate limit where applicable, 502/503 upstream provider failure).

### 5.4.1 Provider error codes as implemented

`routing/services/providers/` raises structured errors that already carry the
`code` and the HTTP status above. Nothing in the provider layer guesses at a
response: a failure is always reported, never smoothed over.

| Code | Raised when | HTTP | Retried |
| --- | --- | --- | --- |
| `VALIDATION_ERROR` | TruckSafe's own pre-flight guard refused the call (out-of-range coordinate, naive departure time, blank geocode query). No provider request is made. | 400 | No |
| `NO_ROUTE_FOUND` | The provider answered correctly but returned no drivable route. | 404 | No |
| `PLACE_NOT_FOUND` | Geocoding returned no usable candidate. | 404 | No |
| `ROUTING_PROVIDER_RATE_LIMIT` | The provider throttled us (HTTP 429) and the retry budget is exhausted. | 429 | Yes, up to the cap |
| `ROUTING_PROVIDER_NOT_CONFIGURED` | No API key is configured. Raised before any socket is opened; no route is fabricated. | 503 | No |
| `ROUTING_PROVIDER_AUTH_FAILED` | The provider refused the credential it was given (HTTP 401/403). | 503 | No |
| `PROVIDER_REQUEST_REJECTED` | The provider answered HTTP 400: the request **our adapter built** was refused. | 502 | No |
| `ROUTING_PROVIDER_UNAVAILABLE` | HTTP 5xx, an unreachable host, a timeout, or a payload that cannot be trusted. | 502 | 5xx/timeouts yes; unparseable payload no |
| `WEATHER_PROVIDER_UNAVAILABLE` | Reserved for the Stage 5 weather adapter, which reuses this hierarchy. | 502 | Per the same policy |

`details` is always safe to expose: it carries the provider status, the
provider's own error code, `title`/`cause`/`action`, a `correlationId` and the
advertised throttle delay. Credential-bearing query parameters
(`apiKey`, `api_key`, `token`, `secret`) are redacted from every URL that can
reach a message or a log line.

### 5.4.2 Missing credentials are not invalid credentials

These are separate operational problems and must never share a code:

- **Missing** (`ROUTING_PROVIDER_NOT_CONFIGURED`) means no key was configured. The
  message names the setting to set and states that no routes were fabricated.
- **Refused** (`ROUTING_PROVIDER_AUTH_FAILED`) means a key existed, was sent, and
  the provider rejected it. The message must not tell anyone to configure a key,
  because that advice would be wrong.

Both return 503 because the caller can do nothing about either one; they stay
distinguishable in logs.

### 5.4.3 Application validation is not an upstream 400

A HERE HTTP 400 is a rejection of our request, not a complaint about the user's
form. Only TruckSafe's own pre-flight guards may produce `VALIDATION_ERROR`/400;
`PROVIDER_REQUEST_REJECTED`/502 is the upstream case and its wording never
mentions validation.

### 5.4.4 Timeout, retry and `Retry-After` policy

Defaults live in `routing/services/providers/base.py` and are shared by every
adapter, so routing and geocoding cannot drift apart:

- Request timeout: 10 s (`ROUTING_TIMEOUT_SECONDS`, `GEOCODING_TIMEOUT_SECONDS`).
- Retries: 2, so a call makes **at most 3 attempts** (`ROUTING_MAX_RETRIES`,
  `GEOCODING_MAX_RETRIES`).
- Retryable statuses: 429, 500, 502, 503, 504, plus connect/read failures.
  400, 401, 403, 404 and an unparseable payload are never retried.
- Fallback backoff when no header is present: doubling from 0.5 s, so the
  pauses are `0.5 s` then `1.0 s` (`PROVIDER_BACKOFF_SECONDS`).
- **`Retry-After` is honoured.** Both RFC 9110 forms are accepted: a delta in
  seconds and an HTTP-date. The advertised delay replaces the backoff schedule
  for that attempt.
- Ceiling: the advertised delay is clamped to 10 s
  (`PROVIDER_MAX_RETRY_AFTER_SECONDS`) so a hostile or mistaken `Retry-After: 600`
  cannot hold a request open past the budget.
- A malformed, negative or absent header is ignored and the exponential fallback
  applies; unparseable provider prose is never trusted as a delay.
- `Retry-After` never grants extra attempts. It changes how long we wait, not how
  many times we call.
- The provider's **original** advertised value is preserved in
  `details.retryAfterSeconds` even when we slept for less, so logs report the
  throttle truthfully.
- Timeouts surface as `ROUTING_PROVIDER_UNAVAILABLE`/502 today.

### 5.4.5 Deferred to the API layer

The internal exception hierarchy stays as implemented. The public contract is
finalised when the endpoints are built, at which point:

- provider unavailable, provider timeout and missing configuration are assigned
  distinct public statuses (a 504 Gateway Timeout is the leading candidate for a
  pure provider timeout, with 503 for missing configuration);
- public code names are reviewed against the frontend's handling needs.

## 5.5 Contract rules

- Timestamps are ISO 8601 with timezone.
- Distances use miles.
- Wind uses mph.
- Rain and snow rates use inches/hour.
- Load uses pounds.
- Coordinates use latitude/longitude in named fields; GeoJSON geometry uses `[longitude, latitude]`.
- Return per-condition risk levels and combined risk.
- Include weather completeness / warnings.
- Return the recommended route identifier and ranking metrics so the frontend does not independently reimplement ranking.
