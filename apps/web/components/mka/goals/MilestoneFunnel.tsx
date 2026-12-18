'use client'
import React from 'react'
import { Flag } from 'lucide-react'
import type { GoalSummary, ProgramReport } from '@services/mka/goals'
import { fmtPct } from './format'

export function MilestoneFunnel({
  milestones,
  national,
}: {
  milestones: ProgramReport['milestones']
  national: GoalSummary
}) {
  return (
    <section
      aria-labelledby="funnel-title"
      className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
    >
      <h2 id="funnel-title" className="mb-3 text-base font-bold text-gray-900">
        Milestones
      </h2>
      {milestones.length === 0 ? (
        <p className="text-sm text-gray-500">
          No milestones set. A milestone is a lesson members should reach; an
          admin or department head adds them in the program&apos;s settings.
        </p>
      ) : (
        <ul className="space-y-3">
          {milestones.map((m) => {
            if (!m.valid)
              return (
                <li key={m.id} className="text-sm text-gray-400">
                  <Flag aria-hidden="true" className="me-1.5 inline size-3.5" />
                  {m.name} — lesson no longer in the program
                </li>
              )
            const v = national.m1[String(m.id)] ?? null
            return (
              <li key={m.id}>
                <div className="mb-1 text-sm text-gray-800">
                  {m.name} — {fmtPct(v)}
                </div>
                <div
                  role="img"
                  aria-label={`${m.name}: ${fmtPct(v)} of members reached it`}
                  className="h-2.5 w-full overflow-hidden rounded-full bg-gray-100"
                >
                  <div
                    className="h-full rounded-full bg-teal-600"
                    style={{ width: `${Math.max(0, Math.min(100, v ?? 0))}%` }}
                  />
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
