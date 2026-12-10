import type { Checkpoint, RiskLevel } from '../../types/api'
import { Card, CardContent, CardHeader, CardTitle } from '../ui/Card'
import { RiskBadge } from '../ui/Badge'
import { formatDateTime, formatMiles, valueWithUnit } from '../../lib/format'
import { X, Droplets, Snowflake, Wind, AlertTriangle } from 'lucide-react'

interface Props {
   routeNumber: number
   checkpoint: Checkpoint
   onClose: () => void
}

export function CheckpointDetailPanel({ routeNumber, checkpoint, onClose }: Props) {
   const cp = checkpoint
   return (
      <Card className="border-blue-200">
         <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>
               Route {routeNumber} · Checkpoint {cp.sequence}
               {cp.kind && cp.kind !== 'interval' ? (
                  <span className="ml-1 text-xs font-normal normal-case text-slate-400">
                     ({cp.kind})
                  </span>
               ) : null}
            </CardTitle>
            <button
               type="button"
               onClick={onClose}
               className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
               aria-label="Close checkpoint details"
            >
               <X className="h-4 w-4" />
            </button>
         </CardHeader>
         <CardContent className="space-y-3">
            <div className="flex items-center justify-between">
               <div className="text-xs text-slate-600">
                  <p>{formatMiles(cp.distance_from_origin_miles)} from origin</p>
                  <p>ETA {formatDateTime(cp.estimated_arrival_at)}</p>
               </div>
               <RiskBadge level={cp.risk.combined} />
            </div>

            <ul className="divide-y divide-slate-100 rounded-lg border border-slate-100">
               <ConditionRow
                  icon={<Wind className="h-4 w-4 text-slate-400" />}
                  label="Wind"
                  value={valueWithUnit(cp.weather.wind_mph, 'wind')}
                  level={cp.risk.wind}
               />
               <ConditionRow
                  icon={<Droplets className="h-4 w-4 text-slate-400" />}
                  label="Rain"
                  value={valueWithUnit(cp.weather.rain_inches_per_hour, 'rain')}
                  level={cp.risk.rain}
               />
               <ConditionRow
                  icon={<Snowflake className="h-4 w-4 text-slate-400" />}
                  label="Snow"
                  value={valueWithUnit(cp.weather.snow_inches_per_hour, 'snow')}
                  level={cp.risk.snow}
               />
            </ul>

            {cp.load_rule_label && (
               <p className="flex items-start gap-1.5 rounded-md bg-orange-50 px-2.5 py-1.5 text-xs text-orange-700 ring-1 ring-orange-600/20">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{cp.load_rule_label}</span>
               </p>
            )}

            {cp.weather_status && cp.weather_status !== 'complete' && (
               <p className="flex items-start gap-1.5 rounded-md bg-slate-50 px-2.5 py-1.5 text-xs text-slate-600 ring-1 ring-slate-200">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>
                     Weather data {cp.weather_status}. Missing conditions are reported as Unknown,
                     never Low.
                  </span>
               </p>
            )}

            <p className="text-[10px] text-slate-400">
               Source: {cp.weather.provider ?? 'provider'} · forecast for{' '}
               {formatDateTime(cp.weather.forecast_for)} · fetched{' '}
               {formatDateTime(cp.weather.fetched_at)}
            </p>
         </CardContent>
      </Card>
   )
}

function ConditionRow({
   icon,
   label,
   value,
   level,
}: {
   icon: React.ReactNode
   label: string
   value: string
   level: RiskLevel
}) {
   return (
      <li className="flex items-center justify-between px-3 py-2">
         <span className="flex items-center gap-2 text-sm text-slate-700">
            {icon}
            {label}
            <span className="text-xs text-slate-400">{value}</span>
         </span>
         <RiskBadge level={level} />
      </li>
   )
}
