import { useCallback, useEffect, useMemo, useState } from 'react'
import { Map as MapIcon } from 'lucide-react'
import { useForecastCorridor, usePlanTrip } from './hooks/react-query/query-hooks/trips.hooks'
import type { Checkpoint, ForecastVariable, TripPlanRequest } from './types/api'
import { Header } from './components/layout/Header'
import { TripForm } from './components/trip/TripForm'
import { ForecastControls } from './components/heatmap/ForecastControls'
import { RouteComparison } from './components/routes/RouteComparison'
import { CheckpointDetailPanel } from './components/checkpoint/CheckpointDetailPanel'
import { PlannerMap } from './components/map/PlannerMap'
import {
   ForecastSkeleton,
   MapSkeleton,
   RouteListSkeleton,
} from './components/ui/Skeletons'

interface SelectedCheckpoint {
   routeId: string
   checkpoint: Checkpoint
}

// Pre-fill so the demo is one click from a result.
const SEED = {
   origin: { label: 'Boston, MA', latitude: 42.3601, longitude: -71.0589 },
   destination: { label: 'Chicago, IL', latitude: 41.8781, longitude: -87.6298 },
   loadWeight: '20000',
   interval: 10,
} as const

export default function App() {
   const plan = usePlanTrip()
   const trip = plan.data?.data

   const [selectedRouteId, setSelectedRouteId] = useState<string | null>(null)
   const [selected, setSelected] = useState<SelectedCheckpoint | null>(null)

   const [offsetHours, setOffsetHours] = useState(6)
   const [debouncedOffset, setDebouncedOffset] = useState(6)
   const [variable, setVariable] = useState<ForecastVariable>('wind')
   const [showHeatmap, setShowHeatmap] = useState(true)

   const routes = trip?.routes ?? []
   const tripId = trip?.trip_id ?? null

   // On a new plan, select the recommended (or first) route and reset selection.
   useEffect(() => {
      if (!trip) return
      setSelectedRouteId(trip.recommended_route_id ?? trip.routes[0]?.id ?? null)
      setSelected(null)
   }, [trip?.trip_id]) // eslint-disable-line react-hooks/exhaustive-deps

   // Debounce the slider so route/heatmap queries don't fire on every tick.
   useEffect(() => {
      const t = window.setTimeout(() => setDebouncedOffset(offsetHours), 300)
      return () => window.clearTimeout(t)
   }, [offsetHours])

   const corridor = useForecastCorridor(tripId, debouncedOffset, {
      routeId: selectedRouteId,
      variable,
      enabled: showHeatmap,
   })
   const heatmapPoints = useMemo(() => corridor.data?.points ?? [], [corridor.data])

   const selectedRoute = routes.find((r) => r.id === selectedRouteId) ?? routes[0]

   const handleSelectRoute = useCallback((id: string) => {
      setSelectedRouteId(id)
      setSelected(null)
   }, [])

   const handlePlan = (req: TripPlanRequest) => plan.mutate(req)

   return (
      <div className="flex h-screen flex-col bg-slate-50">
         <Header />

         <main className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-auto p-3 lg:grid-cols-12 lg:overflow-hidden">
            {/* Left: inputs + forecast controls */}
            <aside className="space-y-3 lg:col-span-3 lg:min-h-0 lg:overflow-y-auto">
               <TripForm
                  onSubmit={handlePlan}
                  isSubmitting={plan.isPending}
                  error={plan.error}
                  defaultValue={{
                     origin: SEED.origin,
                     destination: SEED.destination,
                     loadWeight: SEED.loadWeight,
                     interval: SEED.interval,
                  }}
               />
               {plan.isPending && <ForecastSkeleton />}
               {trip && !plan.isPending && (
                  <ForecastControls
                     offsetHours={offsetHours}
                     onOffsetChange={setOffsetHours}
                     variable={variable}
                     onVariableChange={setVariable}
                     showHeatmap={showHeatmap}
                     onToggleHeatmap={setShowHeatmap}
                     isFetching={corridor.isFetching}
                  />
               )}
            </aside>

            {/* Center: map */}
            <section className="relative overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:col-span-6">
               <div className="h-[55vh] w-full lg:h-full">
                  {plan.isPending ? (
                     <MapSkeleton />
                  ) : routes.length > 0 && selectedRoute ? (
                     <PlannerMap
                        routes={routes}
                        selectedRouteId={selectedRoute.id}
                        onSelectRoute={handleSelectRoute}
                        onSelectCheckpoint={(routeId, checkpoint) =>
                           setSelected({ routeId, checkpoint })
                        }
                        selectedCheckpointId={selected?.checkpoint.id ?? null}
                        heatmapPoints={heatmapPoints}
                        showHeatmap={showHeatmap}
                     />
                  ) : (
                     <EmptyMap hasError={!!plan.error} />
                  )}
               </div>
            </section>

            {/* Right: checkpoint detail + route comparison */}
            <aside className="space-y-3 lg:col-span-3 lg:min-h-0 lg:overflow-y-auto">
               {selected && !plan.isPending && (
                  <CheckpointDetailPanel
                     routeNumber={
                        routes.find((r) => r.id === selected.routeId)?.route_number ?? 1
                     }
                     checkpoint={selected.checkpoint}
                     onClose={() => setSelected(null)}
                  />
               )}
               {plan.isPending ? (
                  <RouteListSkeleton />
               ) : trip && routes.length > 0 ? (
                  <RouteComparison
                     routes={routes}
                     selectedRouteId={selectedRoute?.id ?? null}
                     onSelect={handleSelectRoute}
                     recommendedRouteId={trip.recommended_route_id}
                     noSafeRouteReason={trip.no_safe_route_reason}
                     warnings={trip.warnings}
                  />
               ) : (
                  <div className="rounded-xl border border-dashed border-slate-300 bg-white p-6 text-center text-sm text-slate-500">
                     Route options will appear here after you generate them.
                  </div>
               )}
            </aside>
         </main>
      </div>
   )
}

function EmptyMap({ hasError }: { hasError: boolean }) {
   return (
      <div className="flex h-full w-full flex-col items-center justify-center gap-2 text-center text-slate-400">
         <MapIcon className="h-10 w-10" />
         <p className="text-sm">
            {hasError
               ? 'Could not load routes. Adjust the trip details and try again.'
               : 'Enter a trip and generate routes to see them on the map.'}
         </p>
      </div>
   )
}
