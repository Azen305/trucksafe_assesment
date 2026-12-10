import { ShieldCheck, FlaskConical } from 'lucide-react'
import { isMockEnabled } from '../../config/mock'

export function Header() {
   const demo = isMockEnabled()
   return (
      <header className="flex items-center justify-between border-b border-slate-200 bg-white px-4 py-2.5">
         <div className="flex items-center gap-2">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-blue-700 text-white">
               <ShieldCheck className="h-5 w-5" />
            </span>
            <div className="leading-tight">
               <p className="text-sm font-semibold text-slate-900">TruckSafe</p>
               <p className="text-[11px] text-slate-500">Weather-aware truck route planner</p>
            </div>
         </div>
         {demo && (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-100 px-2.5 py-1 text-[11px] font-medium text-amber-800 ring-1 ring-amber-600/20">
               <FlaskConical className="h-3.5 w-3.5" /> Demo data
            </span>
         )}
      </header>
   )
}
