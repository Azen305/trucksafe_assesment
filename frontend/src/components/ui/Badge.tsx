import type { HTMLAttributes } from 'react'
import type { RiskLevel } from '../../types/api'
import { RISK_META } from '../../lib/risk'
import { cn } from '../../lib/utils'

export function Badge({ className, ...props }: HTMLAttributes<HTMLSpanElement>) {
   return (
      <span
         className={cn(
            'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium',
            className
         )}
         {...props}
      />
   )
}

/** Risk pill that pairs colour with a text label (docs/08 8.4: not colour alone). */
export function RiskBadge({
   level,
   className,
   label,
}: {
   level: RiskLevel
   className?: string
   label?: string
}) {
   const meta = RISK_META[level] ?? RISK_META.unknown
   return (
      <Badge className={cn(meta.badgeClass, className)}>
         <span className={cn('h-2 w-2 rounded-full', meta.dotClass)} aria-hidden />
         {label ?? meta.label}
      </Badge>
   )
}
