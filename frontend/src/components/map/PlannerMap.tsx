import { memo, useMemo } from 'react'
import { MapContainer, TileLayer, Polyline, CircleMarker, Tooltip } from 'react-leaflet'
import type { Checkpoint, ForecastPoint, RouteOption } from '../../types/api'
import { riskHex, riskLabel, routeColor } from '../../lib/risk'
import { formatClock } from '../../lib/format'
import { FitBounds } from './FitBounds'
import { RiskLegend } from './RiskLegend'
import { MovingTruck } from './MovingTruck'

type LatLng = [number, number]

/** GeoJSON coords are [lng, lat]; Leaflet wants [lat, lng]. */
const toLatLngs = (coords: [number, number][]): LatLng[] =>
   coords.map(([lng, lat]) => [lat, lng])

interface Props {
   routes: RouteOption[]
   selectedRouteId: string | null
   onSelectRoute: (routeId: string) => void
   onSelectCheckpoint: (routeId: string, checkpoint: Checkpoint) => void
   selectedCheckpointId?: string | null
   heatmapPoints: ForecastPoint[]
   showHeatmap: boolean
}

const DEFAULT_CENTER: LatLng = [40.5, -77.5]

export function PlannerMap({
   routes,
   selectedRouteId,
   onSelectRoute,
   onSelectCheckpoint,
   selectedCheckpointId,
   heatmapPoints,
   showHeatmap,
}: Props) {
   const selected = routes.find((r) => r.id === selectedRouteId) ?? routes[0]

   // Converting 10k+ vertices per route is the hot path: do it once per plan,
   // not on every render (slider, hover, checkpoint selection).
   const paths = useMemo(() => {
      const byId = new Map<string, LatLng[]>()
      routes.forEach((r) => byId.set(r.id, toLatLngs(r.geometry.coordinates)))
      return byId
   }, [routes])

   const fitPositions = useMemo<LatLng[]>(() => {
      const pts: LatLng[] = []
      paths.forEach((ll) => {
         if (ll.length) pts.push(ll[0], ll[ll.length - 1])
      })
      return pts
   }, [paths])

   const selectedPath = useMemo<LatLng[]>(
      () => (selected ? paths.get(selected.id) ?? [] : []),
      [selected, paths]
   )

   const heatPositions = useMemo<LatLng[]>(
      () => (showHeatmap ? heatmapPoints.map((p) => [p.latitude, p.longitude]) : []),
      [showHeatmap, heatmapPoints]
   )

   return (
      <div className="relative h-full w-full">
         <MapContainer
            center={DEFAULT_CENTER}
            zoom={6}
            scrollWheelZoom
            preferCanvas
            style={{ height: '100%', width: '100%' }}
         >
            <TileLayer
               url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
               attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            />

            <FitBounds positions={[...fitPositions, ...heatPositions]} />

            {/* All route geometries; the selected one is emphasized (docs/08 8.3). */}
            {routes.map((route) => (
               <RouteLine
                  key={route.id}
                  route={route}
                  positions={paths.get(route.id) ?? []}
                  isSelected={route.id === selected?.id}
                  onSelectRoute={onSelectRoute}
               />
            ))}

            {/* Weather heatmap along the selected route corridor. */}
            {showHeatmap && <HeatLayer points={heatmapPoints} />}

            {/* Checkpoints for the selected route (geometry + points stay visible). */}
            {selected?.checkpoints.map((cp) => {
               const active = cp.id === selectedCheckpointId
               return (
                  <CircleMarker
                     key={cp.id}
                     center={[cp.latitude, cp.longitude]}
                     radius={active ? 9 : 7}
                     pathOptions={{
                        color: active ? '#0f172a' : '#ffffff',
                        weight: active ? 3 : 1.5,
                        fillColor: riskHex(cp.risk.combined),
                        fillOpacity: 0.95,
                     }}
                     eventHandlers={{ click: () => onSelectCheckpoint(selected.id, cp) }}
                  >
                     <Tooltip direction="top" offset={[0, -4]}>
                        <span>
                           <strong>CP {cp.sequence}</strong> · {riskLabel(cp.risk.combined)}
                           <br />
                           ETA {formatClock(cp.estimated_arrival_at)}
                        </span>
                     </Tooltip>
                  </CircleMarker>
               )
            })}

            {/* Truck parked at the starting point of the selected route. */}
            <MovingTruck positions={selectedPath} />

            {/* Origin / destination endpoints of the selected route. */}
            {selected && selectedPath.length > 1 &&
               (() => {
                  const ll = selectedPath
                  const end = ll[ll.length - 1]
                  return [ll[0], end].map((pos, i) => (
                     <CircleMarker
                        key={`endpoint-${i}`}
                        center={pos}
                        radius={7}
                        pathOptions={{
                           color: '#ffffff',
                           weight: 2,
                           fillColor: i === 0 ? '#16a34a' : '#0f172a',
                           fillOpacity: 1,
                        }}
                     >
                        <Tooltip direction="top">{i === 0 ? 'Origin' : 'Destination'}</Tooltip>
                     </CircleMarker>
                  ))
               })()}
         </MapContainer>

         <RiskLegend className="absolute bottom-3 left-3 z-[1000] max-w-[220px]" />
      </div>
   )
}

const RouteLine = memo(function RouteLine({
   route,
   positions,
   isSelected,
   onSelectRoute,
}: {
   route: RouteOption
   positions: LatLng[]
   isSelected: boolean
   onSelectRoute: (routeId: string) => void
}) {
   return (
      <Polyline
         positions={positions}
         pathOptions={{
            color: routeColor(route.route_number),
            weight: isSelected ? 6 : 3,
            opacity: isSelected ? 0.95 : 0.4,
         }}
         eventHandlers={{ click: () => onSelectRoute(route.id) }}
      >
         <Tooltip sticky direction="top">
            Route {route.route_number}
            {route.is_recommended ? ' · Recommended' : ''}
         </Tooltip>
      </Polyline>
   )
})

const HeatLayer = memo(function HeatLayer({ points }: { points: ForecastPoint[] }) {
   return (
      <>
         {points.map((p, i) => (
            <CircleMarker
               key={`heat-${i}`}
               center={[p.latitude, p.longitude]}
               radius={9}
               pathOptions={{
                  color: riskHex(p.level),
                  weight: 0,
                  fillColor: riskHex(p.level),
                  fillOpacity: 0.3,
                  interactive: false,
               }}
            />
         ))}
      </>
   )
})
