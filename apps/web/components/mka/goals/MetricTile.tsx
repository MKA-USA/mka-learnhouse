'use client'
import React from 'react'
import { cn } from '@/lib/utils'
import type { TargetStatus } from '@services/mka/goals'
import { TONE_CLASS } from '@components/mka/compliance/badges'
import { targetLine } from './logic'

const behind = (s: string) => s === 'behind' || s === 'pace_behind'

export function MetricTile({
  label,
  value,
  sub,
  target,
  children,
  className,
}: {
  label: string
  value: string
  sub?: React.ReactNode
  target?: TargetStatus
  /** Extra control rendered under the value (e.g. the milestone select). */
  children?: React.ReactNode
  className?: string
}) {
  return (
    <div className={cn('rounded-xl bg-white p-4 nice-shadow', className)}>
      <div className="text-xs font-medium text-gray-500">{label}</div>
      <div className="mt-1 text-2xl font-bold tracking-tight tabular-nums text-gray-900">
        {value}
      </div>
      {sub ? <div className="mt-0.5 text-xs text-gray-400">{sub}</div> : null}
      {children ? <div className="mt-2">{children}</div> : null}
      {target ? (
        <p
          className={cn(
            'mt-2 inline-block rounded-md px-1.5 py-0.5 text-xs font-medium',
            behind(target.state)
              ? TONE_CLASS.amber.chip
              : 'bg-gray-50 text-gray-700'
          )}
        >
          {targetLine(target)}
        </p>
      ) : null}
    </div>
  )
}
