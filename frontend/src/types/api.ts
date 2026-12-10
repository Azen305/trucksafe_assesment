/**
 * API domain types for the TruckSafe React client.
 *
 * These mirror the proposed contract in `docs/05-api-contract.md` and the
 * persisted values in the backend (`routing/enums.py`, `routing/models.py`,
 * `weather/models.py`, `risk_engine/services/*`). Keeping them in one module
 * means the React Query hooks and the UI share a single source of truth.
 *
 * Conventions (docs/05 5.5):
 *   - Timestamps are ISO 8601 with timezone.
 *   - Distances use miles; wind mph; rain/snow inches per hour; load pounds.
 *   - Named lat/lng fields use latitude/longitude; GeoJSON uses [lng, lat].
 */

/* ------------------------------------------------------------------ */
/* Enums (string values match backend TextChoices)                     */
/* ------------------------------------------------------------------ */

/**
 * Combined or per-condition risk classification (`routing.enums.RiskLevel`).
 * `unknown` is a real state: missing weather must never be reported as `low`.
 */
export type RiskLevel = 'low' | 'moderate' | 'high' | 'severe' | 'no_travel' | 'unknown'

/** How complete the weather sampling for a checkpoint is. */
export type WeatherStatus = 'complete' | 'partial' | 'unavailable'

/** What a checkpoint row represents along the route. */
export type CheckpointKind = 'origin' | 'interval' | 'destination'

/** Allowed weather sampling intervals in miles (docs/01 1.4). */
export type CheckpointInterval = 10 | 25 | 50

/** Routing provider identifier (`routing.enums.RouteProvider`). */
export type RouteProvider = 'here'

/**
 * Public error codes carried in the `{ error: { code } }` envelope
 * (docs/05 5.4.1). Kept as a union so the UI can branch on the ones it
 * handles specially; widen to `string` at the edges for forward compatibility.
 */
export type TruckSafeErrorCode =
   | 'VALIDATION_ERROR'
   | 'NO_ROUTE_FOUND'
   | 'PLACE_NOT_FOUND'
   | 'ROUTING_PROVIDER_RATE_LIMIT'
   | 'ROUTING_PROVIDER_NOT_CONFIGURED'
   | 'ROUTING_PROVIDER_AUTH_FAILED'
   | 'PROVIDER_REQUEST_REJECTED'
   | 'ROUTING_PROVIDER_UNAVAILABLE'
   | 'WEATHER_PROVIDER_UNAVAILABLE'

/* ------------------------------------------------------------------ */
/* Error envelope                                                      */
/* ------------------------------------------------------------------ */

/** Consistent error body for every non-2xx response (docs/05 5.4). */
export interface ApiErrorBody {
   error: {
      /** Stable machine code, e.g. `WEATHER_PROVIDER_UNAVAILABLE`. */
      code: TruckSafeErrorCode | string
      /** Human-readable, safe to display. */
      message: string
      /** Provider diagnostics; always safe to expose (credentials redacted). */
      details?: Record<string, unknown>
   }
}

/* ------------------------------------------------------------------ */
/* Geometry                                                            */
/* ------------------------------------------------------------------ */

/** Minimal GeoJSON LineString; coordinates are `[longitude, latitude]`. */
export interface GeoJSONLineString {
   type: 'LineString'
   coordinates: [number, number][]
}

/* ------------------------------------------------------------------ */
/* Checkpoints                                                         */
/* ------------------------------------------------------------------ */

/** Raw forecast readings for one checkpoint (nulls are preserved, never 0). */
export interface CheckpointWeather {
   wind_mph: number | null
   rain_inches_per_hour: number | null
   snow_inches_per_hour: number | null
   /** Arrival time the forecast was selected for (provenance, docs/08 8.5). */
   forecast_for?: string | null
   /** When the provider was queried. */
   fetched_at?: string | null
   provider?: string | null
}

/** Per-condition plus combined classification for one checkpoint. */
export interface CheckpointRisk {
   wind: RiskLevel
   rain: RiskLevel
   snow: RiskLevel
   combined: RiskLevel
}

/** A sampled point along a route (docs/05 5.1 checkpoints[]). */
export interface Checkpoint {
   id?: string
   /** 0 for the optional origin sample, 1..N for interval checkpoints. */
   sequence: number
   kind?: CheckpointKind
   latitude: number
   longitude: number
   distance_from_origin_miles: number
   estimated_arrival_at: string
   weather_status?: WeatherStatus
   weather: CheckpointWeather
   risk: CheckpointRisk
   /** Code of a load-dependent wind rule that changed the classification. */
   load_rule_applied?: string | null
   /** Human-readable explanation of the applied load rule (docs/08 8.5). */
   load_rule_label?: string | null
   /** Non-fatal caveats to surface next to the risk. */
   warnings?: string[]
}

/* ------------------------------------------------------------------ */
/* Routes                                                              */
/* ------------------------------------------------------------------ */

/** Route-level risk summary (docs/05 5.1 risk_summary; model fields). */
export interface RiskSummary {
   severe_miles: number
   high_miles: number
   no_travel_miles?: number
   unknown_miles?: number
   /** Null when the route could not be fully evaluated (docs/04 4.1). */
   average_risk_score: number | null
   contains_no_travel: boolean
   weather_data_complete: boolean
}

/** One route alternative returned by the routing provider. */
export interface RouteOption {
   id: string
   /** 1-based alternative index as returned by the provider. */
   route_number: number
   provider?: RouteProvider
   distance_miles: number
   duration_seconds: number
   estimated_arrival_at: string | null
   geometry: GeoJSONLineString
   risk_summary: RiskSummary
   /** True only when the backend identified this as the recommended route. */
   is_recommended?: boolean
   ranking_position?: number | null
   ranking_reason?: string
   checkpoints: Checkpoint[]
}

/* ------------------------------------------------------------------ */
/* Trip planning                                                       */
/* ------------------------------------------------------------------ */

/** A resolved place used in a plan request. */
export interface PlaceInput {
   label: string
   latitude: number
   longitude: number
}

/** Body for `POST /api/v1/trips/plan/` (docs/05 5.1). */
export interface TripPlanRequest {
   origin: PlaceInput
   destination: PlaceInput
   /** ISO 8601 with timezone/offset. */
   departure_at: string
   load_weight_lb: number
   checkpoint_interval_miles: CheckpointInterval
}

/** Response for `POST /api/v1/trips/plan/`. */
export interface TripPlanResponse {
   trip_id: string
   departure_at: string
   load_weight_lb: number
   checkpoint_interval_miles: CheckpointInterval
   /** Null when no route is eligible (all contain No Travel). */
   recommended_route_id: string | null
   routes: RouteOption[]
   warnings: string[]
   /** Explains why nothing was recommended, when applicable. */
   no_safe_route_reason?: string
}

/* ------------------------------------------------------------------ */
/* Places / geocoding                                                  */
/* ------------------------------------------------------------------ */

/** A normalized place suggestion (docs/05 5.2). */
export interface PlaceSuggestion {
   label: string
   latitude: number
   longitude: number
   /** Provider metadata needed for selection; shape is provider-specific. */
   place_id?: string
   provider?: string
   address?: string
   category?: string
}

/** Response for `GET /api/v1/places/search/?q=...`. */
export interface PlaceSearchResponse {
   results: PlaceSuggestion[]
}

/* ------------------------------------------------------------------ */
/* Forecast corridor (heatmap)                                         */
/* ------------------------------------------------------------------ */

/** The weather variable a heatmap slice represents (docs/08 8.6). */
export type ForecastVariable = 'wind' | 'rain' | 'snow' | 'combined'

/** One georeferenced point/segment for the heatmap (docs/05 5.3). */
export interface ForecastPoint {
   latitude: number
   longitude: number
   distance_from_origin_miles?: number
   /** Raw measurement value; null where the provider had no data. */
   value?: number | null
   /** Unit of `value` (mph or inches/hour). */
   unit?: string
   /** Risk classification driving the heatmap colour. */
   level: RiskLevel
}

/** Response for `GET /api/v1/trips/{trip_id}/forecast-corridor/`. */
export interface ForecastCorridorResponse {
   trip_id: string
   /** Offset from trip departure, 0..48 hours. */
   offset_hours: number
   variable?: ForecastVariable
   points: ForecastPoint[]
   weather_data_complete?: boolean
   warnings?: string[]
}
