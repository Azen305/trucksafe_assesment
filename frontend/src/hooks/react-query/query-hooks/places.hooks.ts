import axiosInstance from '../../../config/api/axios-instance'
import { endpoints } from '../../../config/api/endpoints'
import { asMockResponse, isMockEnabled, wait } from '../../../config/mock'
import { searchPlacesMock } from '../../../mocks/tripData'
import type { PlaceSearchResponse, PlaceSuggestion } from '../../../types/api'
import { useQuery } from '@tanstack/react-query'
import { placeKeys } from '../query-keys/places.keys'

/**
 * Places / geocoding hooks for the trip form's origin & destination inputs.
 *
 * Backs `GET /api/v1/places/search/?q=...` (docs/05 5.2). Debouncing rapid
 * keystrokes is a UI concern and should be applied by the caller (the query
 * stays keyed on the trimmed term so completed lookups are cached).
 */

/** Minimum characters before hitting the provider (avoids noisy 1-char calls). */
export const DEFAULT_MIN_QUERY_LENGTH = 2

export const searchPlaces = async (query: string) => {
   if (isMockEnabled()) {
      await wait(250)
      return asMockResponse<PlaceSearchResponse>(searchPlacesMock(query))
   }
   const res = await axiosInstance.get<PlaceSearchResponse>(
      endpoints.places.SEARCH,
      { params: { q: query.trim() } }
   )
   return res
}

interface UsePlaceSearchOptions {
   /** Wait until the term is this long before fetching. */
   minLength?: number
   /** Extra gate (e.g. only run when the field is focused). */
   enabled?: boolean
}

/**
 * Address autocomplete suggestions. Returns `PlaceSuggestion[]` (empty until a
 * valid term is typed). Both `{ results: [...] }` and a bare array response are
 * accepted so a small backend shape change never crashes the field.
 */
export const usePlaceSearch = (
   query: string,
   { minLength = DEFAULT_MIN_QUERY_LENGTH, enabled = true }: UsePlaceSearchOptions = {}
) =>
   useQuery({
      queryKey: placeKeys.search(query),
      queryFn: () => searchPlaces(query),
      enabled: enabled && query.trim().length >= minLength,
      // Suggestions rarely change within a session; cache aggressively.
      staleTime: 5 * 60_000,
      select: (res): PlaceSuggestion[] => {
         const data = res?.data as PlaceSearchResponse | PlaceSuggestion[] | undefined
         if (Array.isArray(data)) return data
         return data?.results ?? []
      },
   })
