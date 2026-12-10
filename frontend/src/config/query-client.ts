import { QueryClient } from '@tanstack/react-query'
import { isNormalizedApiError } from './api/axios-instance'

/**
 * Shared QueryClient factory for the TruckSafe app.
 *
 * The provider wiring (`<QueryClientProvider>`) lives in the app entry point;
 * this module only defines the caching/retry defaults so every screen behaves
 * consistently and no component re-implements them.
 */

/**
 * Retry policy aligned with the documented error codes (docs/05 5.4.1):
 *   - Client errors (400/404) and refused/invalid requests are terminal: the
 *     server gave a definitive answer, so retrying wastes a request.
 *   - Network/timeout and 5xx/throttle are transient and worth a couple more
 *     attempts (the backend already applies its own provider retry budget, so
 *     the client keeps this small).
 */
const shouldRetry = (failureCount: number, error: unknown): boolean => {
   if (isNormalizedApiError(error)) {
      const { status, isNetworkError, isTimeoutError } = error
      // 4xx answers are final (validation, not found, refused).
      if (status >= 400 && status < 500 && status !== 429) return false
      if (status >= 500 || isNetworkError || isTimeoutError) {
         return failureCount < 2
      }
      return failureCount < 1
   }
   // Unknown shape: be conservative and retry once.
   return failureCount < 1
}

export const createQueryClient = (): QueryClient =>
   new QueryClient({
      defaultOptions: {
         queries: {
            // Planning results are stable for a trip; reuse within a session.
            staleTime: 60_000,
            gcTime: 5 * 60_000,
            retry: shouldRetry,
            refetchOnWindowFocus: false,
         },
         mutations: {
            retry: false,
         },
      },
   })
