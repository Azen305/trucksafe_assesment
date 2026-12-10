import type { AxiosResponse } from 'axios'

/**
 * Demo / mock data switch.
 *
 * The backend `views.py`/`urls.py` are still placeholders, so the planner page
 * cannot hit real endpoints yet. When mock mode is ON (the default) the request
 * functions in the React Query hooks resolve generated `TripPlanResponse` /
 * forecast / place data instead of calling the network, so the map, heatmap and
 * risk UI can be demonstrated end-to-end.
 *
 * Set `VITE_USE_MOCK=false` (see .env.example) to disable it and call the real
 * Django API. The UI renders a visible "Demo data" badge while this is active so
 * synthetic values are never mistaken for provider output.
 */
const env: Record<string, string | undefined> =
   ((import.meta as unknown as { env?: Record<string, string | undefined> }).env) ?? {}

export const isMockEnabled = (): boolean => env.VITE_USE_MOCK !== 'false'

/** Simulate provider latency so loading/skeleton states are exercised. */
export const wait = (ms: number): Promise<void> =>
   new Promise((resolve) => setTimeout(resolve, ms))

/**
 * Wrap mock payload in the shape the hooks' `select` expects
 * (`res.data`), so switching between mock and axios needs no hook changes.
 */
export const asMockResponse = <T>(data: T, status = 200): AxiosResponse<T> =>
   ({
      data,
      status,
      statusText: 'OK',
      headers: {},
      config: { headers: {} as Record<string, string> },
   }) as unknown as AxiosResponse<T>

/** Small deterministic PRNG (mulberry32) so demo data is stable per seed. */
export function seededRandom(seed: number): () => number {
   let a = seed >>> 0
   return () => {
      a |= 0
      a = (a + 0x6d2b79f5) | 0
      let t = Math.imul(a ^ (a >>> 15), 1 | a)
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296
   }
}
