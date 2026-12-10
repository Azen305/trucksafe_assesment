import type { ForecastVariable } from '../types/api'

/** Formatting helpers so numbers/dates render consistently across panels. */

/** e.g. 215.4 -> "215.4 mi". */
export function formatMiles(value: number | null | undefined, digits = 1): string {
   if (value === null || value === undefined || Number.isNaN(value)) return '--'
   return `${value.toFixed(digits)} mi`
}

/** e.g. 13200s -> "3h 40m"; under an hour -> "40m". */
export function formatDuration(seconds: number | null | undefined): string {
   if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '--'
   const total = Math.round(seconds)
   const hours = Math.floor(total / 3600)
   const minutes = Math.round((total % 3600) / 60)
   if (hours && minutes) return `${hours}h ${minutes}m`
   if (hours) return `${hours}h`
   return `${minutes}m`
}

/** ISO -> locale clock, e.g. "4:40 PM". */
export function formatClock(iso: string | null | undefined): string {
   if (!iso) return '--'
   const d = new Date(iso)
   if (Number.isNaN(d.getTime())) return '--'
   return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}

/** ISO -> "Dec 10, 4:40 PM". */
export function formatDateTime(iso: string | null | undefined): string {
   if (!iso) return '--'
   const d = new Date(iso)
   if (Number.isNaN(d.getTime())) return '--'
   return d.toLocaleString([], {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
   })
}

/** Average risk score -> 2dp or "unavailable" when null (docs/04 4.1). */
export function formatRiskScore(score: number | null | undefined): string {
   if (score === null || score === undefined || Number.isNaN(score)) return 'unavailable'
   return score.toFixed(2)
}

/** Load weight in pounds with thousands separators. */
export function formatLoadLb(lb: number | null | undefined): string {
   if (lb === null || lb === undefined || Number.isNaN(lb)) return '--'
   return `${Math.round(lb).toLocaleString()} lb`
}

/** Slider label; offsets are relative to planned departure (docs/06 6.3). */
export function formatForecastOffset(hours: number): string {
   if (hours === 0) return 'At departure'
   if (hours === 1) return '1 hour after departure'
   return `${hours} hours after departure`
}

export const FORECAST_VARIABLE_LABELS: Record<ForecastVariable, string> = {
   wind: 'Wind speed (mph)',
   rain: 'Rain rate (in/hr)',
   snow: 'Snow rate (in/hr)',
   combined: 'Combined risk',
}

/** Unit suffix used when a raw forecast value is shown next to a level. */
export function valueWithUnit(
   value: number | null | undefined,
   variable: ForecastVariable
): string {
   if (value === null || value === undefined) return 'no data'
   const unit = variable === 'wind' ? 'mph' : 'in/hr'
   return `${value.toFixed(variable === 'wind' ? 0 : 2)} ${unit}`
}
