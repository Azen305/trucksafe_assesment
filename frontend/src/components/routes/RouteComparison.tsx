import type { RouteOption } from '../../types/api'
import { Card, CardContent, CardHeader, CardTitle } from '../ui/Card'
import { RouteCard } from './RouteCard'
import { AlertTriangle, Info, Layers } from 'lucide-react'

interface Props {
   routes: RouteOption[]
   selectedRouteId: string | null
   onSelect: (id: string) => void
   recommendedRouteId: string | null
   noSafeRouteReason?: string
   warnings?: string[]
}

export function RouteComparison({
   routes,
   selectedRouteId,
   onSelect,
   recommendedRouteId,
   noSafeRouteReason,
   warnings,
}: Props) {
   return (
      <Card>
         <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="flex items-center gap-2">
               <Layers className="h-4 w-4 text-blue-700" /> Route options ({routes.length})
            </CardTitle>
         </CardHeader>
         <CardContent className="space-y-3">
            {routes.length < 3 && (
               <p className="flex items-center gap-1.5 rounded-md bg-slate-50 px-2.5 py-1.5 text-xs text-slate-600 ring-1 ring-slate-200">
                  <Info className="h-3.5 w-3.5" /> Fewer than three route alternatives were available.
               </p>
            )}
            {!recommendedRouteId && (
               <p className="flex items-start gap-1.5 rounded-md bg-red-50 px-2.5 py-1.5 text-xs text-red-700 ring-1 ring-red-600/20">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{noSafeRouteReason ?? 'No route is recommended as safe for this load.'}</span>
               </p>
            )}
            {warnings
               ?.filter((w) => !w.toLowerCase().includes('no route is recommended'))
               .map((w, i) => (
                  <p
                     key={i}
                     className="flex items-start gap-1.5 rounded-md bg-amber-50 px-2.5 py-1.5 text-xs text-amber-700 ring-1 ring-amber-600/20"
                  >
                     <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                     <span>{w}</span>
                  </p>
               ))}

            {routes.map((route) => (
               <RouteCard
                  key={route.id}
                  route={route}
                  selected={route.id === (selectedRouteId ?? routes[0]?.id)}
                  onSelect={onSelect}
               />
            ))}
         </CardContent>
      </Card>
   )
}
