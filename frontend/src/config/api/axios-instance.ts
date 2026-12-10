import axios, {
   AxiosError,
   AxiosInstance,
   AxiosResponse,
} from 'axios'
import type { ApiErrorBody } from '../../types/api'

/**
 * ---------------------------------------------------------
 * Types
 * ---------------------------------------------------------
 */

/**
 * Predictable error shape surfaced to the rest of the app instead of a raw
 * AxiosError. Mirrors the reference project's `NormalizedApiError` and carries
 * TruckSafe's `{ error: { code, message, details } }` envelope (docs/05 5.4).
 */
export interface NormalizedApiError {
   message: string
   status: number
   /** Stable provider/`TruckSafe` code, e.g. `WEATHER_PROVIDER_UNAVAILABLE`. */
   code?: string
   /** Full raw response body, when present. */
   data?: unknown
   /** Provider diagnostics from the error envelope. */
   details?: Record<string, unknown>
   isNetworkError?: boolean
   isTimeoutError?: boolean
}

/**
 * ---------------------------------------------------------
 * Environment / constants
 * ---------------------------------------------------------
 */

/**
 * Vite exposes config on `import.meta.env`. Read defensively so this module
 * still imports cleanly in environments without the Vite client types.
 */
const env: Record<string, string | undefined> =
   ((import.meta as unknown as { env?: Record<string, string | undefined> }).env) ?? {}

/** Base URL for all API requests; override via `VITE_API_BASE_URL`. */
const API_BASE_URL = env.VITE_API_BASE_URL ?? 'http://localhost:8000/api/v1'

/**
 * Request timeout. Route planning fans out to the routing and weather
 * providers, so it is intentionally generous. Adjust per-call if needed.
 */
const REQUEST_TIMEOUT = 60000

/**
 * ---------------------------------------------------------
 * Error normalization
 * ---------------------------------------------------------
 */

/** True when the payload uses TruckSafe's documented error envelope. */
const hasErrorEnvelope = (value: unknown): value is ApiErrorBody =>
   typeof value === 'object' &&
   value !== null &&
   'error' in value &&
   typeof (value as ApiErrorBody).error === 'object' &&
   (value as ApiErrorBody).error !== null

/**
 * Convert an unknown Axios/network error into `NormalizedApiError`.
 * Keeping this centralized means components never parse raw AxiosErrors.
 */
export const normalizeAxiosError = (error: AxiosError): NormalizedApiError => {
   const raw = error.response?.data
   const envelope = hasErrorEnvelope(raw) ? raw.error : undefined

   const isTimeoutError =
      error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT'
   const isNetworkError = !error.response

   return {
      message:
         envelope?.message ||
         (isTimeoutError
            ? 'The request timed out. Please try again.'
            : isNetworkError
              ? 'Network error. Check your connection and try again.'
              : 'Something went wrong. Please try again.'),
      status: error.response?.status ?? 0,
      code: envelope?.code ?? error.code,
      data: raw,
      details: envelope?.details,
      isNetworkError,
      isTimeoutError,
   }
}

/** Convenience for `catch (e)` blocks and React Query `error` objects. */
export const isNormalizedApiError = (
   value: unknown
): value is NormalizedApiError =>
   typeof value === 'object' &&
   value !== null &&
   'message' in value &&
   'status' in value

/** Safely extract a display message from anything thrown. */
export const getErrorMessage = (error: unknown, fallback = 'Request failed'): string =>
   isNormalizedApiError(error) ? error.message : fallback

/** Safely extract a TruckSafe error code from anything thrown. */
export const getErrorCode = (error: unknown): string | undefined =>
   isNormalizedApiError(error) ? error.code : undefined

/**
 * ---------------------------------------------------------
 * Axios instance
 * ---------------------------------------------------------
 */

/**
 * Single HTTP client for the app. Every request flows through it so base URL,
 * timeout and error normalization stay standardized. TruckSafe's API contract
 * is unauthenticated, so there is no token/refresh handling here.
 */
const axiosInstance: AxiosInstance = axios.create({
   baseURL: API_BASE_URL,
   timeout: REQUEST_TIMEOUT,
   headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
   },
})

// Return successful responses untouched so hooks can `select` `res.data`.
axiosInstance.interceptors.response.use(
   (response: AxiosResponse) => response,
   (error: AxiosError) => Promise.reject(normalizeAxiosError(error))
)

export default axiosInstance
