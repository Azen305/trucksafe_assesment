import type { RiskLevel } from '../types/api'

/**
 * Risk presentation (docs/08 8.4): consistent semantics for the six states.
 * Never rely on colour alone - every level also carries a text label used in
 * markers' tooltips, badges and the legend.
 */
export const RISK_ORDER: RiskLevel[] = [
   'low',
   'moderate',
   'high',
   'severe',
   'no_travel',
   'unknown',
]

interface RiskMeta {
   label: string
   /** Hex for map primitives (Leaflet needs real colours, not Tailwind names). */
   hex: string
   /** Tailwind classes for badges/chips. */
   badgeClass: string
   /** Tailwind class for a legend swatch dot. */
   dotClass: string
}

export const RISK_META: Record<RiskLevel, RiskMeta> = {
   low: {
      label: 'Low',
      hex: '#16a34a',
      badgeClass: 'bg-green-100 text-green-800 ring-1 ring-green-600/20',
      dotClass: 'bg-risk-low',
   },
   moderate: {
      label: 'Moderate',
      hex: '#eab308',
      badgeClass: 'bg-yellow-100 text-yellow-800 ring-1 ring-yellow-600/20',
      dotClass: 'bg-risk-moderate',
   },
   high: {
      label: 'High',
      hex: '#f97316',
      badgeClass: 'bg-orange-100 text-orange-800 ring-1 ring-orange-600/20',
      dotClass: 'bg-risk-high',
   },
   severe: {
      label: 'Severe',
      hex: '#dc2626',
      badgeClass: 'bg-red-100 text-red-800 ring-1 ring-red-600/20',
      dotClass: 'bg-risk-severe',
   },
   no_travel: {
      label: 'No Travel',
      hex: '#7f1d1d',
      badgeClass: 'bg-red-950 text-red-100 ring-1 ring-red-500/30',
      dotClass: 'bg-risk-no_travel',
   },
   unknown: {
      label: 'Unknown',
      hex: '#94a3b8',
      badgeClass: 'bg-slate-100 text-slate-600 ring-1 ring-slate-500/20',
      dotClass: 'bg-risk-unknown',
   },
}

export const riskHex = (level: RiskLevel | undefined | null): string =>
   RISK_META[(level ?? 'unknown') as RiskLevel].hex

export const riskLabel = (level: RiskLevel | undefined | null): string =>
   RISK_META[(level ?? 'unknown') as RiskLevel].label

/** Severity rank for comparisons (Low=0 .. No Travel=4); unknown is unranked. */
export const riskRank = (level: RiskLevel): number => {
   const index = RISK_ORDER.indexOf(level)
   return index === -1 || level === 'unknown' ? -1 : index
}

/** Distinct, accessible colours for up to three route polylines. */
export const ROUTE_COLORS = ['#1d4ed8', '#0d9488', '#7c3aed']

export const routeColor = (routeNumber: number): string =>
   ROUTE_COLORS[(routeNumber - 1 + ROUTE_COLORS.length) % ROUTE_COLORS.length]
