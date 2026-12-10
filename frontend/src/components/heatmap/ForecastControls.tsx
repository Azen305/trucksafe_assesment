import type { ForecastVariable } from '../../types/api'
import { Card, CardContent, CardHeader, CardTitle } from '../ui/Card'
import { FORECAST_VARIABLE_LABELS, formatForecastOffset } from '../../lib/format'
import { Loader2, Flame } from 'lucide-react'

interface Props {
   offsetHours: number
   onOffsetChange: (hours: number) => void
   variable: ForecastVariable
   onVariableChange: (v: ForecastVariable) => void
   showHeatmap: boolean
   onToggleHeatmap: (on: boolean) => void
   isFetching: boolean
   min?: number
   max?: number
}

const VARS: ForecastVariable[] = ['wind', 'rain', 'snow', 'combined']

/**
 * Heatmap layer + 0-48h forecast slider (docs/08 8.6). Offsets are relative to
 * planned departure. Rapid drags are debounced in App; already-fetched slices
 * are cached by the query key, so revisiting an offset is instant.
 */
export function ForecastControls({
   offsetHours,
   onOffsetChange,
   variable,
   onVariableChange,
   showHeatmap,
   onToggleHeatmap,
   isFetching,
   min = 0,
   max = 48,
}: Props) {
   return (
      <Card>
         <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="flex items-center gap-2">
               <Flame className="h-4 w-4 text-orange-600" /> Weather heatmap
            </CardTitle>
            <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-600">
               <input
                  type="checkbox"
                  checked={showHeatmap}
                  onChange={(e) => onToggleHeatmap(e.target.checked)}
                  className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
               />
               Show layer
            </label>
         </CardHeader>
         <CardContent className="space-y-3">
            <div>
               <label className="mb-1 block text-xs font-medium text-slate-600" htmlFor="fc-var">
                  Represented variable
               </label>
               <select
                  id="fc-var"
                  value={variable}
                  onChange={(e) => onVariableChange(e.target.value as ForecastVariable)}
                  className="h-9 w-full rounded-lg border border-slate-300 bg-white px-2 text-sm focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
               >
                  {VARS.map((v) => (
                     <option key={v} value={v}>
                        {FORECAST_VARIABLE_LABELS[v]}
                     </option>
                  ))}
               </select>
            </div>

            <div className="flex items-center justify-between text-xs text-slate-600">
               <span className="font-medium">{formatForecastOffset(offsetHours)}</span>
               {isFetching && showHeatmap && (
                  <span className="flex items-center gap-1 text-slate-400">
                     <Loader2 className="h-3.5 w-3.5 animate-spin" /> loading slice
                  </span>
               )}
            </div>
            <input
               type="range"
               className="ts-range"
               min={min}
               max={max}
               step={1}
               value={offsetHours}
               disabled={!showHeatmap}
               onChange={(e) => onOffsetChange(Number(e.target.value))}
               aria-label="Forecast hours after departure"
            />
            <div className="flex justify-between text-[10px] text-slate-400">
               <span>{min}h</span>
               <span>{Math.round((min + max) / 2)}h</span>
               <span>{max}h after departure</span>
            </div>
         </CardContent>
      </Card>
   )
}
