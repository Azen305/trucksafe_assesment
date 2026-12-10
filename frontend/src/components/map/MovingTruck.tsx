import { useEffect } from 'react'
import { useMap } from 'react-leaflet'
import L from 'leaflet'

type LatLng = [number, number]

interface Props {
   /** Route path as [lat, lng] pairs. */
   positions: LatLng[]
}

const TRUCK_SVG = `
<svg viewBox="0 0 48 28" width="40" height="24" xmlns="http://www.w3.org/2000/svg">
  <rect x="1" y="4" width="28" height="16" rx="2" fill="#1d4ed8" stroke="#fff" stroke-width="1.5"/>
  <path d="M30 9h9l7 7v4H30z" fill="#f59e0b" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/>
  <path d="M33 11h5l4 5h-9z" fill="#bfdbfe"/>
  <circle cx="10" cy="22" r="4" fill="#0f172a" stroke="#fff" stroke-width="1.5"/>
  <circle cx="38" cy="22" r="4" fill="#0f172a" stroke="#fff" stroke-width="1.5"/>
</svg>`

/** A truck icon parked at the route's starting point, upright, facing east or west to match the direction of travel. */
export function MovingTruck({ positions }: Props) {
   const map = useMap()

   useEffect(() => {
      if (positions.length < 2) return

      // Always upright: never rotate. Face east or west by flipping horizontally
      // according to the overall direction of travel.
      const last = positions[positions.length - 1]
      const headingWest = last[1] < positions[0][1]
      const transform = headingWest ? 'scaleX(-1)' : 'none'

      const icon = L.divIcon({
         className: 'ts-truck-icon',
         html: `<div class="ts-truck-inner" style="transform:${transform}">${TRUCK_SVG}</div>`,
         iconSize: [40, 24],
         iconAnchor: [20, 12],
      })
      const marker = L.marker(positions[0], {
         icon,
         interactive: false,
         keyboard: false,
         zIndexOffset: 1000,
      }).addTo(map)

      return () => {
         marker.remove()
      }
   }, [map, positions])

   return null
}
