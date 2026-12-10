import { RISK_META, RISK_ORDER } from '../../lib/risk'
import { cn } from '../../lib/utils'

/**
 * Risk legend (docs/08 8.4): a visible key pairing each colour with its text
 * label so risk is never conveyed by colour alone.
 */
export function RiskLegend({ className }: { className?: string }) {
   return (
      <div
         className={cn(
            'rounded-lg border border-slate-200 bg-white/95 p-3 text-xs shadow-md backdrop-blur',
            className
         )}
      >
         <p className="mb-2 font-semibold text-slate-700">Checkpoint / forecast risk</p>
         <ul className="grid grid-cols-2 gap-x-4 gap-y-1">
            {RISK_ORDER.map((level) => {
               const meta = RISK_META[level]
               return (
                  <li key={level} className="flex items-center gap-2 text-slate-600">
                     <span
                        className="h-3 w-3 rounded-full ring-1 ring-black/5"
                        style={{ backgroundColor: meta.hex }}
                        aria-hidden
                     />
                     {meta.label}
                  </li>
               )
            })}
         </ul>
         <p className="mt-2 text-[10px] leading-tight text-slate-400">
            Unknown = no usable forecast; never shown as Low.
         </p>
      </div>
   )
}
