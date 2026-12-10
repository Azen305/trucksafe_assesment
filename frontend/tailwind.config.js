/** @type {import('tailwindcss').Config} */
export default {
   content: ['./index.html', './src/**/*.{ts,tsx}'],
   theme: {
      extend: {
         colors: {
            // TruckSafe risk palette (single source referenced in src/lib/risk.ts).
            risk: {
               low: '#16a34a',
               moderate: '#eab308',
               high: '#f97316',
               severe: '#dc2626',
               no_travel: '#7f1d1d',
               unknown: '#94a3b8',
            },
         },
      },
   },
   plugins: [],
}
