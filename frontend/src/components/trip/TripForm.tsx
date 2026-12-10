import { useState, type FormEvent } from 'react'
import { AlertCircle, Loader2, Truck } from 'lucide-react'
import type { CheckpointInterval, PlaceInput, TripPlanRequest } from '../../types/api'
import { Button } from '../ui/Button'
import { Input } from '../ui/Input'
import { Label } from '../ui/Label'
import { Select } from '../ui/Select'
import { Card, CardContent, CardHeader, CardTitle } from '../ui/Card'
import { PlaceAutocomplete } from './PlaceAutocomplete'
import { getErrorMessage } from '../../config/api/axios-instance'

interface Props {
   onSubmit: (req: TripPlanRequest) => void
   isSubmitting: boolean
   /** Error thrown by the plan mutation (normalized API error or unknown). */
   error: unknown
   defaultValue?: Partial<{
      origin: PlaceInput | null
      destination: PlaceInput | null
      loadWeight: string
      interval: CheckpointInterval
   }>
}

const pad = (n: number) => String(n).padStart(2, '0')
const toLocalInputValue = (d: Date) =>
   `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`

const INTERVALS: CheckpointInterval[] = [10, 25, 50]

/** Departure defaults to +1h, rounded up to the next 15 minutes. */
const defaultDeparture = () => {
   const d = new Date(Date.now() + 60 * 60 * 1000)
   d.setSeconds(0, 0)
   d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15)
   return toLocalInputValue(d)
}

type Errors = Partial<Record<'origin' | 'destination' | 'departure' | 'load' | 'interval', string>>

export function TripForm({ onSubmit, isSubmitting, error, defaultValue }: Props) {
   const [origin, setOrigin] = useState<PlaceInput | null>(defaultValue?.origin ?? null)
   const [destination, setDestination] = useState<PlaceInput | null>(
      defaultValue?.destination ?? null
   )
   const [departure, setDeparture] = useState<string>(defaultDeparture())
   const [loadWeight, setLoadWeight] = useState<string>(defaultValue?.loadWeight ?? '20000')
   const [interval, setInterval] = useState<CheckpointInterval>(defaultValue?.interval ?? 10)
   const [errors, setErrors] = useState<Errors>({})

   const validate = (): Errors => {
      const e: Errors = {}
      if (!origin) e.origin = 'Select a valid origin place.'
      if (!destination) e.destination = 'Select a valid destination place.'
      if (origin && destination && origin.latitude === destination.latitude && origin.longitude === destination.longitude)
         e.destination = 'Origin and destination must differ.'
      if (!departure || Number.isNaN(new Date(departure).getTime()))
         e.departure = 'Enter a departure date and time.'
      const lb = Number(loadWeight)
      if (!loadWeight.trim() || Number.isNaN(lb) || lb <= 0)
         e.load = 'Enter a positive load weight in pounds.'
      if (!INTERVALS.includes(interval)) e.interval = 'Choose 10, 25 or 50 miles.'
      return e
   }

   const handleSubmit = (ev: FormEvent) => {
      ev.preventDefault()
      const e = validate()
      setErrors(e)
      if (Object.keys(e).length > 0 || isSubmitting) return

      onSubmit({
         origin: origin as PlaceInput,
         destination: destination as PlaceInput,
         departure_at: new Date(departure).toISOString(),
         load_weight_lb: Number(loadWeight),
         checkpoint_interval_miles: interval,
      })
   }

   const apiError = error ? getErrorMessage(error, 'Could not plan this route.') : null

   return (
      <Card>
         <CardHeader>
            <CardTitle className="flex items-center gap-2">
               <Truck className="h-4 w-4 text-blue-700" /> Trip details
            </CardTitle>
         </CardHeader>
         <CardContent>
            <form onSubmit={handleSubmit} className="space-y-4" noValidate>
               <PlaceAutocomplete
                  id="origin"
                  label="Origin"
                  value={origin}
                  onChange={(p) => {
                     setOrigin(p)
                     if (p) setErrors((s) => ({ ...s, origin: undefined }))
                  }}
                  placeholder="Search a city or address"
               />
               {errors.origin && <FieldError msg={errors.origin} />}

               <PlaceAutocomplete
                  id="destination"
                  label="Destination"
                  value={destination}
                  onChange={(p) => {
                     setDestination(p)
                     if (p) setErrors((s) => ({ ...s, destination: undefined }))
                  }}
                  placeholder="Search a city or address"
               />
               {errors.destination && <FieldError msg={errors.destination} />}

               <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div>
                     <Label htmlFor="departure">Departure (date & time)</Label>
                     <Input
                        id="departure"
                        type="datetime-local"
                        value={departure}
                        onChange={(e) => setDeparture(e.target.value)}
                     />
                     {errors.departure && <FieldError msg={errors.departure} />}
                  </div>
                  <div>
                     <Label htmlFor="load">Load weight (lb)</Label>
                     <Input
                        id="load"
                        type="number"
                        min={0}
                        step={500}
                        inputMode="numeric"
                        value={loadWeight}
                        onChange={(e) => setLoadWeight(e.target.value)}
                     />
                     {errors.load && <FieldError msg={errors.load} />}
                  </div>
               </div>

               <div>
                  <Label htmlFor="interval">Weather checkpoint interval</Label>
                  <Select
                     id="interval"
                     value={interval}
                     onChange={(e) => setInterval(Number(e.target.value) as CheckpointInterval)}
                  >
                     {INTERVALS.map((i) => (
                        <option key={i} value={i}>
                           Every {i} miles
                        </option>
                     ))}
                  </Select>
               </div>

               <Button type="submit" size="lg" className="w-full" disabled={isSubmitting}>
                  {isSubmitting ? (
                     <>
                        <Loader2 className="h-4 w-4 animate-spin" /> Planning routes…
                     </>
                  ) : (
                     'Generate route options'
                  )}
               </Button>

               {apiError && (
                  <p className="flex items-start gap-2 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 ring-1 ring-red-600/20">
                     <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                     <span>{apiError}</span>
                  </p>
               )}
            </form>
         </CardContent>
      </Card>
   )
}

function FieldError({ msg }: { msg: string }) {
   return (
      <p className="mt-1 flex items-center gap-1 text-xs text-red-600">
         <AlertCircle className="h-3.5 w-3.5" />
         {msg}
      </p>
   )
}
