import axiosInstance from '../../../config/api/axios-instance'
import { endpoints } from '../../../config/api/endpoints'
import { asMockResponse, isMockEnabled, wait } from '../../../config/mock'
import {
   generateForecastCorridor,
   generateTripPlan,
} from '../../../mocks/tripData'
import type {
   ForecastCorridorResponse,
   ForecastVariable,
   TripPlanRequest,
   TripPlanResponse,
} from '../../../types/api'
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query'
import { TripsKeys, tripKeys } from '../query-keys/trips.keys'

/**
 * Trip planning + forecast-corridor hooks.
 *
 * Pattern follows the reference `query-hooks/*.hooks.ts`: a thin exported
 * request function per call, wrapped by a `useQuery`/`useMutation` hook with a
 * stable key and a `select` that unwraps `res.data`. Each raw function honours
 * demo mode (`VITE_USE_MOCK`) so the UI works before the backend exists.
 */

/** Hard bounds for the forecast slider (docs/05 5.3). */
export const FORECAST_MIN_OFFSET_HOURS = 0
export const FORECAST_MAX_OFFSET_HOURS = 48

const clampOffset = (offsetHours: number): number =>
   Math.min(
      FORECAST_MAX_OFFSET_HOURS,
      Math.max(FORECAST_MIN_OFFSET_HOURS, offsetHours)
   )

/* ------------------------------------------------------------------ */
/* Plan routes  POST /trips/plan/                                      */
/* ------------------------------------------------------------------ */

export const planTrip = async (body: TripPlanRequest) => {
   if (isMockEnabled()) {
      await wait(900)
      return asMockResponse<TripPlanResponse>(generateTripPlan(body))
   }
   const res = await axiosInstance.post<TripPlanResponse>(
      endpoints.trips.PLAN,
      body
   )
   return res
}

/**
 * Submit a trip-planning request from the form. Modeled as a mutation because
 * it is an explicit user action (never fired on every keystroke or slider move,
 * per docs/08 8.6) and can be expensive server-side.
 *
 * `data` on success is the full `AxiosResponse`; use `data?.data` for the
 * `TripPlanResponse` and read `trip_id` from there.
 */
export const usePlanTrip = () => {
   return useMutation({
      mutationFn: planTrip,
      mutationKey: [TripsKeys.PLAN],
   })
}

/* ------------------------------------------------------------------ */
/* Forecast corridor  GET /trips/{trip_id}/forecast-corridor/          */
/* ------------------------------------------------------------------ */

interface ForecastQuery {
   tripId: string
   offsetHours: number
   routeId?: string | null
   variable?: ForecastVariable
}

export const getForecastCorridor = async ({
   tripId,
   offsetHours,
   routeId,
   variable = 'wind',
}: ForecastQuery) => {
   const hours = clampOffset(offsetHours)
   if (isMockEnabled()) {
      await wait(400)
      return asMockResponse<ForecastCorridorResponse>(
         generateForecastCorridor(tripId, hours, routeId, variable)
      )
   }
   const res = await axiosInstance.get<ForecastCorridorResponse>(
      endpoints.trips.FORECAST_CORRIDOR(tripId),
      { params: { offset_hours: hours, route_id: routeId ?? undefined, variable } }
   )
   return res
}

export interface UseForecastCorridorOptions {
   routeId?: string | null
   variable?: ForecastVariable
   enabled?: boolean
}

/**
 * Heatmap slice for a trip at a departure-relative offset.
 *
 * `keepPreviousData` keeps the prior slice on screen while the next one loads,
 * so dragging the 0-48h slider does not flicker; already-fetched (offset,
 * route, variable) combinations stay cached under their own key (docs/08 8.6).
 * Enable once a `tripId` exists.
 */
export const useForecastCorridor = (
   tripId: string | null | undefined,
   offsetHours: number,
   { routeId, variable = 'wind', enabled = true }: UseForecastCorridorOptions = {}
) =>
   useQuery({
      queryKey: tripKeys.forecastCorridor(tripId ?? '', offsetHours, routeId, variable),
      queryFn: () =>
         getForecastCorridor({
            tripId: tripId as string,
            offsetHours,
            routeId,
            variable,
         }),
      enabled: !!tripId && enabled,
      placeholderData: keepPreviousData,
      // Slices are cheap to cache; avoid refetching when the slider returns.
      staleTime: 5 * 60_000,
      select: (res) => res?.data ?? null,
   })
