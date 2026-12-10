/**
 * Trip React Query keys.
 *
 * Centralized key definitions so cache reads/writes and invalidation can never
 * drift between hooks. Enum values are the stable root of every key; parameter
 * suffixes are added via the `tripKeys` factory below.
 */
export enum TripsKeys {
   PLAN = 'trips-plan',
   FORECAST_CORRIDOR = 'trips-forecast-corridor',
}

/** Structured key builders for parameterized trip queries. */
export const tripKeys = {
   /** Root for all trip cache entries (broad invalidation). */
   all: [TripsKeys.PLAN] as const,
   /** A planned trip for a specific request payload. */
   plan: () => [TripsKeys.PLAN] as const,
   /** Forecast slice for one trip, route, variable and departure-relative offset. */
   forecastCorridor: (
      tripId: string,
      offsetHours: number,
      routeId?: string | null,
      variable?: string
   ) =>
      [
         TripsKeys.FORECAST_CORRIDOR,
         tripId,
         offsetHours,
         routeId ?? 'recommended',
         variable ?? 'wind',
      ] as const,
   /** All forecast slices for a trip (invalidate across offsets). */
   forecastCorridorAll: (tripId: string) =>
      [TripsKeys.FORECAST_CORRIDOR, tripId] as const,
}
