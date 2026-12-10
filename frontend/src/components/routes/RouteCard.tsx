import type { RouteOption } from '../../types/api'
import { Badge } from '../ui/Badge'
import { cn } from '../../lib/utils'
import { routeColor } from '../../lib/risk'
import {
   formatDateTime,
   formatDuration,
   formatMiles,
   formatRiskScore,
} from '../../lib/format'
import { AlertTriangle, CheckCircle2, Clock, Gauge, Route as RouteIcon, Snowflake } from 'lucide-react'

interface Props {
   route: RouteOption
   selected: boolean
   onSelect: (id: string) => void
}

export function RouteCard({ route, selected, onSelect }: Props) {
   const rs = route.risk_summary
   return (
      <button
         type="button"
         onClick={() => onSelect(route.id)}
         className={cn(
            'w-full rounded-xl border bg-white p-3 text-left transition-shadow',
            selected
               ? 'border-blue-500 ring-2 ring-blue-500/30 shadow-sm'
               : 'border-slate-200 hover:border-slate-300'
         )}
      >
         <div className="mb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
               <span
                  className="inline-flex h-6 w-6 items-center justify-center rounded-full text-xs font-bold text-white"
                  style={{ backgroundColor: routeColor(route.route_number) }}
               >
                  {route.route_number}
               </span>
               <span className="text-sm font-semibold text-slate-800">Route {route.route_number}</span>
               {route.is_recommended && (
                  <Badge className="bg-green-100 text-green-800 ring-1 ring-green-600/20">
                     <CheckCircle2 className="h-3 w-3" /> Recommended
                  </Badge>
               )}
            </div>
            {typeof route.ranking_position === 'number' && (
               <span className="text-[11px] text-slate-400">Rank #{route.ranking_position}</span>
            )}
         </div>

         {rs.contains_no_travel && (
            <p className="mb-2 flex items-center gap-1.5 rounded-md bg-red-50 px-2 py-1 text-xs font-medium text-red-700 ring-1 ring-red-600/20">
               <AlertTriangle className="h-3.5 w-3.5" /> Contains No Travel weather · not recommended
            </p>
         )}
         {!rs.weather_data_complete && (
            <p className="mb-2 flex items-center gap-1.5 rounded-md bg-amber-50 px-2 py-1 text-xs text-amber-700 ring-1 ring-amber-600/20">
               <Snowflake className="h-3.5 w-3.5" /> Weather data incomplete
            </p>
         )}

         <div className="grid grid-cols-2 gap-y-1.5 text-xs text-slate-600">
            <Stat icon={<RouteIcon className="h-3.5 w-3.5" />} label={formatMiles(route.distance_miles)} />
            <Stat icon={<Clock className="h-3.5 w-3.5" />} label={formatDuration(route.duration_seconds)} />
            <Stat icon={<Gauge className="h-3.5 w-3.5" />} label={`Avg risk ${formatRiskScore(rs.average_risk_score)}`} />
            <Stat icon={<Clock className="h-3.5 w-3.5" />} label={`Arrive ${formatDateTime(route.estimated_arrival_at)}`} />
         </div>

         <div className="mt-2 flex items-center gap-3 text-[11px]">
            <MilesPill tone="severe" label="Severe" value={rs.severe_miles} />
            <MilesPill tone="high" label="High" value={rs.high_miles} />
            {rs.unknown_miles ? <MilesPill tone="unknown" label="Unknown" value={rs.unknown_miles} /> : null}
         </div>

         {route.ranking_reason && (
            <p className="mt-2 line-clamp-2 text-[11px] leading-snug text-slate-400">{route.ranking_reason}</p>
         )}
      </button>
   )
}

function Stat({ icon, label }: { icon: React.ReactNode; label: string }) {
   return (
      <span className="flex items-center gap-1.5">
         <span className="text-slate-400">{icon}</span>
         {label}
      </span>
   )
}

function MilesPill({
   tone,
   label,
   value,
}: {
   tone: 'severe' | 'high' | 'unknown'
   label: string
   value: number
}) {
   const cls =
      tone === 'severe'
         ? 'bg-risk-severe/10 text-red-700'
         : tone === 'high'
           ? 'bg-risk-high/10 text-orange-700'
           : 'bg-slate-100 text-slate-600'
   return (
      <span className={cn('inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium', cls)}>
         {label} {formatMiles(value)}
      </span>
   )
}
