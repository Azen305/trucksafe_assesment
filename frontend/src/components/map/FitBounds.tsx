import { useEffect } from 'react'
import { useMap } from 'react-leaflet'
import L from 'leaflet'

type LatLng = [number, number]

/**
 * Non-rendering helper: refits the viewport whenever the visible positions
 * change (new trip, route selection, heatmap on/off). Bounded so it only runs
 * on real changes, avoiding a re-fit on every slider tick.
 */
export function FitBounds({ positions }: { positions: LatLng[] }) {
   const map = useMap()

   const signature =
      positions.length === 0
         ? ''
         : `${positions[0][0]},${positions[0][1]}|${positions[positions.length - 1][0]},${positions[positions.length - 1][1]}|${positions.length}`

   useEffect(() => {
      if (positions.length === 0) return
      const bounds = L.latLngBounds(positions.map((p) => L.latLng(p[0], p[1])))
      map.fitBounds(bounds, { padding: [48, 48], maxZoom: 11 })
      // eslint-disable-next-line react-hooks/exhaustive-deps
   }, [signature, map])

   return null
}
