import { useEffect, useState } from 'react'
import { Layers, Loader2, Truck } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './Card'

const bar = 'animate-pulse rounded bg-slate-200'

const STAGES = [
   'Locating your origin and destination…',
   'Searching the best routes…',
   'Checking weather along each route…',
   'Scoring risk at every checkpoint…',
]

/** Map placeholder shown while routes are being searched. */
export function MapSkeleton() {
   const [stage, setStage] = useState(0)
   useEffect(() => {
      const t = window.setInterval(() => setStage((s) => Math.min(s + 1, STAGES.length - 1)), 2500)
      return () => window.clearInterval(t)
   }, [])

   return (
      <div
         role="status"
         aria-live="polite"
         className="relative flex h-full w-full items-center justify-center overflow-hidden bg-slate-100"
      >
         {/* faint map grid */}
         <div
            className="absolute inset-0 opacity-60"
            style={{
               backgroundImage:
                  'linear-gradient(#e2e8f0 1px, transparent 1px), linear-gradient(90deg, #e2e8f0 1px, transparent 1px)',
               backgroundSize: '48px 48px',
            }}
         />
         {/* route line "drawing" itself */}
         <svg className="absolute inset-0 h-full w-full" viewBox="0 0 400 300" preserveAspectRatio="none">
            <path
               d="M30 240 C 110 80, 170 260, 250 140 S 340 60, 375 70"
               fill="none"
               stroke="#93c5fd"
               strokeWidth="5"
               strokeLinecap="round"
               strokeDasharray="14 12"
               className="ts-route-draw"
               vectorEffect="non-scaling-stroke"
            />
         </svg>
         <div className="relative z-10 flex flex-col items-center gap-3 rounded-xl bg-white/90 px-6 py-5 shadow-lg ring-1 ring-slate-200 backdrop-blur">
            <span className="relative inline-flex h-12 w-12 items-center justify-center rounded-full bg-blue-700 text-white">
               <Truck className="h-6 w-6" />
               <Loader2 className="absolute -inset-1 h-14 w-14 animate-spin text-blue-300" strokeWidth={1.25} />
            </span>
            <p className="text-sm font-semibold text-slate-800">{STAGES[stage]}</p>
            <p className="text-xs text-slate-500">This usually takes a few seconds</p>
         </div>
      </div>
   )
}

function RouteCardSkeleton() {
   return (
      <div className="space-y-2.5 rounded-lg border border-slate-200 p-3">
         <div className="flex items-center justify-between">
            <div className={`${bar} h-4 w-24`} />
            <div className={`${bar} h-5 w-16 rounded-full`} />
         </div>
         <div className="grid grid-cols-3 gap-2">
            <div className={`${bar} h-8`} />
            <div className={`${bar} h-8`} />
            <div className={`${bar} h-8`} />
         </div>
         <div className={`${bar} h-2 w-full rounded-full`} />
         <div className={`${bar} h-3 w-4/5`} />
      </div>
   )
}

/** Placeholder for the route-options panel. */
export function RouteListSkeleton() {
   return (
      <Card aria-busy="true">
         <CardHeader>
            <CardTitle className="flex items-center gap-2">
               <Layers className="h-4 w-4 text-blue-700" /> Finding route options…
            </CardTitle>
         </CardHeader>
         <CardContent className="space-y-3">
            <RouteCardSkeleton />
            <RouteCardSkeleton />
            <RouteCardSkeleton />
         </CardContent>
      </Card>
   )
}

/** Placeholder for the forecast controls panel. */
export function ForecastSkeleton() {
   return (
      <Card aria-busy="true">
         <CardContent className="space-y-3 py-4">
            <div className={`${bar} h-4 w-1/2`} />
            <div className={`${bar} h-2 w-full rounded-full`} />
            <div className="flex gap-2">
               <div className={`${bar} h-8 flex-1`} />
               <div className={`${bar} h-8 flex-1`} />
               <div className={`${bar} h-8 flex-1`} />
            </div>
         </CardContent>
      </Card>
   )
}
