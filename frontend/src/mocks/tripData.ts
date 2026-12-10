import type {
   Checkpoint,
   CheckpointInterval,
   ForecastCorridorResponse,
   ForecastPoint,
   ForecastVariable,
   GeoJSONLineString,
   PlaceSearchResponse,
   PlaceSuggestion,
   RiskLevel,
   RouteOption,
   TripPlanRequest,
   TripPlanResponse,
} from '../types/api'
import { seededRandom } from '../config/mock'

/**
 * Backend simulation for demo mode (docs/05 contract + docs/06 + docs/07 logic).
 *
 * This deliberately re-implements the documented rules so the UI can be shown
 * before the Django endpoints exist. It is NOT shipped logic - the real
 * recommendation comes from the API (contract 5.5). Everything here is
 * deterministic given a request.
 */

const M = Math
const clamp = (v: number, lo: number, hi: number) => M.min(hi, M.max(lo, v))
const round = (v: number, d = 2) => Number(v.toFixed(d))

const toRad = (deg: number) => (deg * M.PI) / 180

/** Great-circle distance in miles. */
export function haversineMiles(
   lat1: number,
   lng1: number,
   lat2: number,
   lng2: number
): number {
   const R = 3958.8
   const dLat = toRad(lat2 - lat1)
   const dLng = toRad(lng2 - lng1)
   const a =
      M.sin(dLat / 2) ** 2 +
      M.cos(toRad(lat1)) * M.cos(toRad(lat2)) * M.sin(dLng / 2) ** 2
   return 2 * R * M.asin(M.sqrt(a))
}

type LatLng = [number, number]

/** Point at fraction `t` (0..1) along a lat/lng polyline (by cumulative distance). */
function pointAt(coords: LatLng[], targetMiles: number): LatLng {
   let acc = 0
   for (let i = 1; i < coords.length; i++) {
      const seg = haversineMiles(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1])
      if (acc + seg >= targetMiles || i === coords.length - 1) {
         const t = seg === 0 ? 0 : (targetMiles - acc) / seg
         return [
            coords[i - 1][0] + (coords[i][0] - coords[i - 1][0]) * t,
            coords[i - 1][1] + (coords[i][1] - coords[i - 1][1]) * t,
         ]
      }
      acc += seg
   }
   return coords[coords.length - 1]
}

function lineLengthMiles(coords: LatLng[]): number {
   let acc = 0
   for (let i = 1; i < coords.length; i++) {
      acc += haversineMiles(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1])
   }
   return acc
}

/**
 * Build a curvy route between two points: a straight spine nudged along the
 * perpendicular by a route-specific sine deviation, so the three alternatives
 * share endpoints but differ in geometry and length.
 */
function buildGeometry(
   origin: LatLng,
   dest: LatLng,
   cfg: { amp: number; waves: number; phase: number },
   steps = 60
): LatLng[] {
   const dLat = dest[0] - origin[0]
   const dLng = dest[1] - origin[1]
   const len = M.max(M.hypot(dLat, dLng), 1e-9)
   // Perpendicular unit vector in (lat, lng) space.
   const perpLat = -dLng / len
   const perpLng = dLat / len
   const pts: LatLng[] = []
   for (let i = 0; i <= steps; i++) {
      const t = i / steps
      const off = cfg.amp * M.sin(cfg.phase + 2 * M.PI * cfg.waves * t) * M.sin(M.PI * t)
      pts.push([
        origin[0] + dLat * t + perpLat * off,
        origin[1] + dLng * t + perpLng * off,
      ])
   }
   pts[0] = origin
   pts[pts.length - 1] = dest
   return pts
}

/* ------------------------------------------------------------------ */
/* Risk classification (verbatim from docs/07)                         */
/* ------------------------------------------------------------------ */

interface FrontCfg {
   windPhase: number
   windWaves: number
   rainPhase: number
   rainWaves: number
   snowPhase: number
   snowWaves: number
}

/** Storm-front intensity in 0..1; `h` shifts the front over forecast hours. */
const front = (phase: number, waves: number, t: number, h: number) =>
   0.5 + 0.5 * M.sin(2 * M.PI * (waves * t + phase) - h / 12)

interface Weather {
   wind_mph: number
   rain_inches_per_hour: number
   snow_inches_per_hour: number
}

function weatherAt(f: FrontCfg, t: number, h: number, rand?: () => number): Weather {
   const jitter = rand ? (rand() - 0.5) * 3 : 0
   return {
      wind_mph: round(
         clamp(8 + 42 * front(f.windPhase, f.windWaves, t, h) ** 1.7 + jitter, 0, 52),
         1
      ),
      rain_inches_per_hour: round(
         clamp((front(f.rainPhase, f.rainWaves, t, h) - 0.5) * 1.4, 0, 0.9),
         3
      ),
      snow_inches_per_hour: round(
         clamp((front(f.snowPhase, f.snowWaves, t, h) - 0.62) * 3.4, 0, 2.8),
         3
      ),
   }
}

const RISK_RANK: Record<RiskLevel, number> = {
   low: 0,
   moderate: 1,
   high: 2,
   severe: 3,
   no_travel: 4,
   unknown: -1,
}

function classifyWind(mph: number, loadLb: number): RiskLevel {
   let level: RiskLevel
   if (mph < 25) level = 'low'
   else if (mph < 35) level = 'moderate'
   else if (mph < 45) level = 'high'
   else if (mph < 55) level = 'severe'
   else level = 'no_travel'
   // Load rules (docs/07 7.3), strict ">" on the load comparison.
   if (level === 'severe' && loadLb > 30000) return 'no_travel'
   if (level === 'high' && loadLb > 40000) return 'severe'
   return level
}

const classifyRain = (r: number): RiskLevel =>
   r < 0.1 ? 'low' : r < 0.25 ? 'moderate' : r < 0.5 ? 'high' : r <= 1.0 ? 'severe' : 'no_travel'

const classifySnow = (s: number): RiskLevel =>
   s < 0.5 ? 'low' : s < 1.0 ? 'moderate' : s < 2.0 ? 'high' : s <= 3.0 ? 'severe' : 'no_travel'

function combinedLevel(...levels: RiskLevel[]): RiskLevel {
   if (levels.some((l) => l === 'unknown')) return 'unknown'
   return levels.reduce((a, b) => (RISK_RANK[b] > RISK_RANK[a] ? b : a), 'low' as RiskLevel)
}

const levelScore = (l: RiskLevel): number | null =>
   l === 'low' || l === 'moderate' || l === 'high' || l === 'severe' ? RISK_RANK[l] : null

/* ------------------------------------------------------------------ */
/* Plan generation                                                     */
/* ------------------------------------------------------------------ */

interface StoredRoute {
   coords: LatLng[]
   total: number
   front: FrontCfg
}
interface StoredPlan {
   loadLb: number
   routes: Map<string, StoredRoute>
}
const planStore = new Map<string, StoredPlan>()

const ROUTE_CFG = [
   { amp: 0.3, waves: 1.3, phase: 0.4, speed: 57 },
   { amp: 0.55, waves: 0.9, phase: 2.1, speed: 50 },
   { amp: 0.2, waves: 1.8, phase: 4.0, speed: 61 },
]

const frontCfgFor = (r: number): FrontCfg => ({
   windPhase: r * 0.7,
   windWaves: 1 + 0.3 * r,
   rainPhase: r * 1.9 + 0.5,
   rainWaves: 0.8 + 0.2 * r,
   snowPhase: r * 1.1 + 2.0,
   snowWaves: 1.2,
})

const fakeId = (prefix: string, n: number) =>
   `${prefix}-demo-${n}-${Math.floor(seededRandom(n * 9871 + 13)() * 1e9).toString(16)}`

function sampleCheckpoints(
   coords: LatLng[],
   total: number,
   interval: CheckpointInterval,
   durationSeconds: number,
   departureMs: number,
   frontCfg: FrontCfg,
   loadLb: number
): Checkpoint[] {
   const checkpoints: Checkpoint[] = []
   const rand = seededRandom(Math.floor(total * 100) + interval)

   const makeAt = (
      distance: number,
      sequence: number,
      kind: NonNullable<Checkpoint['kind']>
   ): Checkpoint => {
      const [lat, lng] = pointAt(coords, distance)
      const elapsedHours = total === 0 ? 0 : (distance / total) * (durationSeconds / 3600)
      const arrival = new Date(departureMs + elapsedHours * 3600_000).toISOString()
      const w = weatherAt(frontCfg, total === 0 ? 0 : distance / total, elapsedHours, rand)
      const wind = classifyWind(w.wind_mph, loadLb)
      const rain = classifyRain(w.rain_inches_per_hour)
      const snow = classifySnow(w.snow_inches_per_hour)
      return {
         id: fakeId('cp', sequence * 31 + kind.length),
         sequence,
         kind,
         latitude: round(lat, 5),
         longitude: round(lng, 5),
         distance_from_origin_miles: round(distance, 2),
         estimated_arrival_at: arrival,
         weather_status: 'complete',
         weather: {
            wind_mph: w.wind_mph,
            rain_inches_per_hour: w.rain_inches_per_hour,
            snow_inches_per_hour: w.snow_inches_per_hour,
            forecast_for: arrival,
            fetched_at: new Date(departureMs).toISOString(),
            provider: 'here',
         },
         risk: { wind, rain, snow, combined: combinedLevel(wind, rain, snow) },
      }
   }

   checkpoints.push(makeAt(0, 0, 'origin'))
   let seq = 1
   for (let d = interval; d < total; d += interval) {
      checkpoints.push(makeAt(d, seq++, 'interval'))
   }
   checkpoints.push(makeAt(total, seq, 'destination'))
   return checkpoints
}

/** Segment-mileage attribution + risk summary (docs/07 7.6). */
function summarize(cpk: Checkpoint[]): RouteOption['risk_summary'] {
   let severe = 0
   let high = 0
   let noTravel = 0
   let unknown = 0
   let weighted = 0
   let scoredMiles = 0
   let containsNoTravel = false

   for (let i = 1; i < cpk.length; i++) {
      const segMiles = cpk[i].distance_from_origin_miles - cpk[i - 1].distance_from_origin_miles
      const level = cpk[i].risk.combined
      if (level === 'severe') severe += segMiles
      else if (level === 'high') high += segMiles
      else if (level === 'no_travel') {
         noTravel += segMiles
         containsNoTravel = true
      } else if (level === 'unknown') unknown += segMiles
      const score = levelScore(level)
      if (score !== null) {
         weighted += score * segMiles
         scoredMiles += segMiles
      }
   }

   return {
      severe_miles: round(severe, 2),
      high_miles: round(high, 2),
      no_travel_miles: round(noTravel, 2),
      unknown_miles: round(unknown, 2),
      average_risk_score: scoredMiles > 0 ? round(weighted / scoredMiles, 4) : null,
      contains_no_travel: containsNoTravel,
      weather_data_complete: unknown === 0,
   }
}

const toLineString = (coords: LatLng[]): GeoJSONLineString => ({
   type: 'LineString',
   coordinates: coords.map(([lat, lng]) => [round(lng, 5), round(lat, 5)] as [number, number]),
})

export function generateTripPlan(req: TripPlanRequest): TripPlanResponse {
   const origin: LatLng = [req.origin.latitude, req.origin.longitude]
   const dest: LatLng = [req.destination.latitude, req.destination.longitude]
   const departureMs = new Date(req.departure_at).getTime()
   const interval = req.checkpoint_interval_miles

   const routes: RouteOption[] = ROUTE_CFG.map((cfg, idx) => {
      const coords = buildGeometry(origin, dest, cfg)
      const total = lineLengthMiles(coords)
      const duration = Math.round((total / cfg.speed) * 3600) + idx * 900
      const frontCfg = frontCfgFor(idx)
      const cpk = sampleCheckpoints(
         coords,
         total,
         interval,
         duration,
         departureMs,
         frontCfg,
         req.load_weight_lb
      )
      const risk_summary = summarize(cpk)
      return {
         id: fakeId('route', idx + 1),
         route_number: idx + 1,
         provider: 'here',
         distance_miles: round(total, 1),
         duration_seconds: duration,
         estimated_arrival_at: cpk[cpk.length - 1].estimated_arrival_at,
         geometry: toLineString(coords),
         risk_summary,
         checkpoints: cpk,
      }
   })

   rankRoutes(routes)

   const eligible = routes.filter((r) => !r.risk_summary.contains_no_travel)
   const recommendedRouteId = eligible.length ? eligible[0].id : null

   const tripId = fakeId('trip', Date.now() % 100000)

   const store: StoredPlan = { loadLb: req.load_weight_lb, routes: new Map() }
   routes.forEach((r, idx) =>
      store.routes.set(r.id, { coords: buildGeometry(origin, dest, ROUTE_CFG[idx]), total: lineLengthMiles(buildGeometry(origin, dest, ROUTE_CFG[idx])), front: frontCfgFor(idx) })
   )
   planStore.set(tripId, store)

   const warnings: string[] = []
   if (!recommendedRouteId) {
      warnings.push(
         'No route is recommended as safe: every route contains No Travel weather for this load.'
      )
   }

   return {
      trip_id: tripId,
      departure_at: req.departure_at,
      load_weight_lb: req.load_weight_lb,
      checkpoint_interval_miles: interval,
      recommended_route_id: recommendedRouteId,
      routes,
      warnings,
      no_safe_route_reason: recommendedRouteId
         ? undefined
         : 'All route alternatives contain No Travel conditions at the requested load.',
   }
}

/** Lexicographic ranking (docs/07 7.7 / recommendation.py). */
function rankRoutes(routes: RouteOption[]): void {
   const key = (r: RouteOption) => [
      r.risk_summary.contains_no_travel ? 1 : 0,
      r.risk_summary.severe_miles,
      r.risk_summary.high_miles,
      r.risk_summary.average_risk_score ?? Number.POSITIVE_INFINITY,
      r.duration_seconds,
      r.risk_summary.weather_data_complete ? 0 : 1,
      r.route_number,
   ]
   const ordered = [...routes].sort((a, b) => {
      const ka = key(a)
      const kb = key(b)
      for (let i = 0; i < ka.length; i++) if (ka[i] !== kb[i]) return ka[i] - kb[i]
      return 0
   })
   const firstEligible = ordered.findIndex((r) => !r.risk_summary.contains_no_travel)
   ordered.forEach((r, i) => {
      r.ranking_position = i + 1
      r.is_recommended = i === firstEligible
      r.ranking_reason =
         i === firstEligible
            ? `Ranked ${i + 1} of ${ordered.length}: recommended as the safest eligible route.`
            : r.risk_summary.contains_no_travel
              ? `Ranked ${i + 1} of ${ordered.length}: not eligible (contains No Travel weather).`
              : `Ranked ${i + 1} of ${ordered.length}.`
   })
}

/* ------------------------------------------------------------------ */
/* Forecast corridor                                                   */
/* ------------------------------------------------------------------ */

export function generateForecastCorridor(
   tripId: string,
   offsetHours: number,
   routeId?: string | null,
   variable: ForecastVariable = 'wind'
): ForecastCorridorResponse {
   const plan = planStore.get(tripId)
   if (!plan) {
      return { trip_id: tripId, offset_hours: offsetHours, variable, points: [], warnings: ['Unknown trip in demo data; plan a route first.'] }
   }
   const [chosenId, stored] =
      (routeId && plan.routes.get(routeId) ? [routeId, plan.routes.get(routeId)!] : null) ||
      ([...plan.routes.entries()][0] as [string, StoredRoute])

   const step = 6
   const points: ForecastPoint[] = []
   const rand = seededRandom(Math.floor(stored.total * 7) + offsetHours + 1)
   for (let d = 0; d <= stored.total; d += step) {
      const [lat, lng] = pointAt(stored.coords, d)
      const t = stored.total === 0 ? 0 : d / stored.total
      const w = weatherAt(stored.front, t, offsetHours, rand)
      const wind = classifyWind(w.wind_mph, plan.loadLb)
      const rain = classifyRain(w.rain_inches_per_hour)
      const snow = classifySnow(w.snow_inches_per_hour)
      const level =
         variable === 'wind' ? wind : variable === 'rain' ? rain : variable === 'snow' ? snow : combinedLevel(wind, rain, snow)
      const value =
         variable === 'wind' ? w.wind_mph : variable === 'rain' ? w.rain_inches_per_hour : variable === 'snow' ? w.snow_inches_per_hour : null
      points.push({
         latitude: round(lat, 5),
         longitude: round(lng, 5),
         distance_from_origin_miles: round(d, 1),
         value,
         unit: variable === 'wind' ? 'mph' : variable === 'combined' ? undefined : 'in/hr',
         level,
      })
   }
   void chosenId
   return { trip_id: tripId, offset_hours: offsetHours, variable, points, weather_data_complete: true, warnings: [] }
}

/* ------------------------------------------------------------------ */
/* Places / geocoding                                                  */
/* ------------------------------------------------------------------ */

const DEMO_PLACES: PlaceSuggestion[] = [
   { label: 'Boston, MA', latitude: 42.3601, longitude: -71.0589 },
   { label: 'New York, NY', latitude: 40.7128, longitude: -74.006 },
   { label: 'Philadelphia, PA', latitude: 39.9526, longitude: -75.1652 },
   { label: 'Pittsburgh, PA', latitude: 40.4406, longitude: -79.9959 },
   { label: 'Cleveland, OH', latitude: 41.4993, longitude: -81.6944 },
   { label: 'Columbus, OH', latitude: 39.9612, longitude: -82.9988 },
   { label: 'Indianapolis, IN', latitude: 39.7684, longitude: -86.1581 },
   { label: 'Chicago, IL', latitude: 41.8781, longitude: -87.6298 },
   { label: 'Detroit, MI', latitude: 42.3314, longitude: -83.0458 },
   { label: 'Buffalo, NY', latitude: 42.8864, longitude: -78.8784 },
   { label: 'Baltimore, MD', latitude: 39.2904, longitude: -76.6122 },
   { label: 'Washington, DC', latitude: 38.9072, longitude: -77.0369 },
]

export function searchPlacesMock(query: string): PlaceSearchResponse {
   const q = query.trim().toLowerCase()
   const results = DEMO_PLACES.filter((p) => p.label.toLowerCase().includes(q)).slice(0, 6)
   return { results }
}
