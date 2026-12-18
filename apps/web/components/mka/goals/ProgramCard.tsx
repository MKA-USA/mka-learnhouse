'use client'
import React from 'react'
import Link from 'next/link'
import { ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { getUriWithOrg } from '@services/config/config'
import type { DepartmentProgram } from '@services/mka/goals'
import { TONE_CLASS } from '@components/mka/compliance/badges'
import { fmtPct } from './format'
import { targetChipLabel } from './logic'

const stateTone = (state: string) =>
  state === 'behind' || state === 'pace_behind'
    ? TONE_CLASS.amber.chip
    : state === 'on_track' || state === 'pace_ahead'
      ? TONE_CLASS.green.chip
      : TONE_CLASS.slate.chip

export function ProgramCard({
  program,
  orgslug,
}: {
  program: DepartmentProgram
  orgslug: string
}) {
  const h = program.headline
  return (
    <li className="min-w-0">
      <Link
        href={getUriWithOrg(
          orgslug,
          `/dash/goals/${encodeURIComponent(program.program_uuid)}`
        )}
        className="flex h-full flex-col rounded-xl bg-white p-4 nice-shadow transition-shadow hover:shadow-lg focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring sm:p-5"
      >
        <div className="flex items-start justify-between gap-3">
          <h3 className="min-w-0 text-base font-bold text-gray-900">
            {program.name}
          </h3>
          <span className="shrink-0 rounded-full bg-gray-100 px-2 py-0.5 text-xs font-medium text-gray-700">
            {program.term.replace('-', '–')}
          </span>
        </div>
        <p
          className={cn(
            'mt-1 line-clamp-2 text-sm',
            program.objective ? 'text-gray-600' : 'text-gray-400'
          )}
        >
          {program.objective || 'No objective set'}
        </p>
        {program.first_snapshot_pending || !h ? (
          <p className="mt-4 text-sm text-gray-500">
            Figures appear after the first nightly update.
          </p>
        ) : (
          <dl className="mt-4 grid grid-cols-2 gap-3">
            <div>
              <dt className="text-xs font-medium text-gray-500">
                Completed the program
              </dt>
              <dd className="mt-0.5 text-2xl font-bold tabular-nums text-gray-900">
                {fmtPct(h.m2)}
              </dd>
              <dd className="text-xs text-gray-400">As of {h.snapshot_date}</dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-gray-500">
                Average progress
              </dt>
              <dd className="mt-0.5 text-2xl font-bold tabular-nums text-gray-900">
                {fmtPct(h.m4)}
              </dd>
              <dd className="text-xs text-gray-400">As of {h.snapshot_date}</dd>
            </div>
          </dl>
        )}
        {program.current_targets.length > 0 ? (
          <ul
            className="mt-4 flex flex-wrap gap-1.5"
            aria-label="Targets this quarter"
          >
            {program.current_targets.map((t, i) => (
              <li
                key={`${t.metric}-${t.milestone_id ?? t.assignment_id ?? ''}-${i}`}
                className={cn(
                  'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset',
                  stateTone(t.state)
                )}
              >
                {targetChipLabel(t)}
              </li>
            ))}
          </ul>
        ) : null}
        {program.last_quarter && program.last_quarter_targets.length > 0 ? (
          <div className="mt-4">
            <p className="text-xs font-medium text-gray-500">
              Q{program.last_quarter} result
            </p>
            <ul
              className="mt-1.5 flex flex-wrap gap-1.5"
              aria-label={`Q${program.last_quarter} result`}
            >
              {program.last_quarter_targets.map((t, i) => (
                <li
                  key={`${t.metric}-${t.milestone_id ?? t.assignment_id ?? ''}-${i}`}
                  className={cn(
                    'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset',
                    stateTone(t.state)
                  )}
                >
                  {targetChipLabel(t)}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <span className="mt-auto inline-flex items-center gap-1 pt-4 text-sm font-medium text-gray-800">
          Open report
          <ArrowRight aria-hidden="true" className="size-4" />
        </span>
      </Link>
    </li>
  )
}
