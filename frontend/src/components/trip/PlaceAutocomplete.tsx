import { useEffect, useRef, useState } from 'react'
import { Loader2, MapPin, X } from 'lucide-react'
import { usePlaceSearch } from '../../hooks/react-query/query-hooks/places.hooks'
import type { PlaceInput } from '../../types/api'
import { Input } from '../ui/Input'
import { Label } from '../ui/Label'
import { cn } from '../../lib/utils'

interface Props {
   label: string
   value: PlaceInput | null
   onChange: (place: PlaceInput | null) => void
   placeholder?: string
   id: string
}

/**
 * Address search + selection backed by `GET /places/search/`.
 * Debounces keystrokes locally; a resolved `PlaceInput` (label + lat/lng) is the
 * only accepted value, so an un-resolved free-text entry fails form validation
 * (docs/08 8.2).
 */
export function PlaceAutocomplete({ label, value, onChange, placeholder, id }: Props) {
   const [text, setText] = useState(value?.label ?? '')
   const [debounced, setDebounced] = useState(value?.label ?? '')
   const [open, setOpen] = useState(false)
   const blurTimer = useRef<number | undefined>(undefined)

   useEffect(() => {
      const t = window.setTimeout(() => setDebounced(text), 250)
      return () => window.clearTimeout(t)
   }, [text])

   const { data: results = [], isFetching } = usePlaceSearch(debounced, {
      enabled: open,
   })

   // Keep the visible text in sync when the parent sets/clears the value.
   useEffect(() => {
      setText(value?.label ?? '')
   }, [value?.label])

   const choose = (place: PlaceInput) => {
      onChange(place)
      setText(place.label)
      setOpen(false)
   }

   const clear = () => {
      onChange(null)
      setText('')
      setOpen(false)
   }

   const invalid = open && debounced.trim().length >= 2 && !isFetching && results.length === 0 && text !== value?.label

   return (
      <div className="relative">
         <Label htmlFor={id}>{label}</Label>
         <div className="relative">
            <MapPin className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <Input
               id={id}
               value={text}
               autoComplete="off"
               placeholder={placeholder}
               onChange={(e) => {
                  setText(e.target.value)
                  if (value) onChange(null)
                  setOpen(true)
               }}
               onFocus={() => setOpen(true)}
               onBlur={() => {
                  blurTimer.current = window.setTimeout(() => setOpen(false), 150)
               }}
               className="pl-9 pr-9"
            />
            {text && (
               <button
                  type="button"
                  onClick={clear}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                  aria-label={`Clear ${label}`}
               >
                  <X className="h-4 w-4" />
               </button>
            )}
         </div>

         {open && (isFetching || results.length > 0 || invalid) && (
            <ul
               className="absolute z-[1200] mt-1 max-h-60 w-full overflow-auto rounded-lg border border-slate-200 bg-white py-1 shadow-lg"
               onMouseDown={() => window.clearTimeout(blurTimer.current)}
            >
               {isFetching && (
                  <li className="flex items-center gap-2 px-3 py-2 text-xs text-slate-500">
                     <Loader2 className="h-3.5 w-3.5 animate-spin" /> Searching…
                  </li>
               )}
               {!isFetching &&
                  results.map((r) => (
                     <li key={`${r.latitude},${r.longitude}`}>
                        <button
                           type="button"
                           onClick={() =>
                              choose({ label: r.label, latitude: r.latitude, longitude: r.longitude })
                           }
                           className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 hover:bg-blue-50"
                        >
                           <MapPin className={cn('h-4 w-4 shrink-0 text-slate-400')} />
                           <span className="truncate">{r.label}</span>
                        </button>
                     </li>
                  ))}
               {invalid && !isFetching && (
                  <li className="px-3 py-2 text-xs text-slate-500">No matching places found.</li>
               )}
            </ul>
         )}
      </div>
   )
}
