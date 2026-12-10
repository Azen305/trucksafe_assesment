/**
 * Places / geocoding React Query keys.
 *
 * Same shape as the trip keys: an enum root plus a factory that appends the
 * normalized search term so identical queries share one cache entry.
 */
export enum PlacesKeys {
   SEARCH = 'places-search',
}

/** Structured key builders for place search queries. */
export const placeKeys = {
   /** Root for all place searches. */
   all: [PlacesKeys.SEARCH] as const,
   /** Suggestions for a single normalized query term. */
   search: (query: string) => [PlacesKeys.SEARCH, query.trim().toLowerCase()] as const,
}
