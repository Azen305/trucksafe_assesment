/**
 * Central endpoint registry for the TruckSafe API.
 *
 * All paths are relative to the `/api/v1` base URL configured on the axios
 * instance (`src/config/api/axios-instance.ts`), so the base path changes in
 * exactly one place. Trailing slashes follow the Django REST Framework
 * convention used throughout `docs/05-api-contract.md`.
 *
 * Mirrors the reference project's `config/api/endpoints.ts` shape: a plain
 * object grouped by domain, with builder functions for parameterised paths.
 */
export const endpoints = {
   trips: {
      /** POST - generate up to three ranked route options. */
      PLAN: 'trips/plan/',
      /** GET - heatmap-ready forecast slice for a departure-relative offset. */
      FORECAST_CORRIDOR: (tripId: string) => `trips/${tripId}/forecast-corridor/`,
   },
   places: {
      /** GET - geocoding / address autocomplete suggestions (`?q=...`). */
      SEARCH: 'places/search/',
   },
} as const
