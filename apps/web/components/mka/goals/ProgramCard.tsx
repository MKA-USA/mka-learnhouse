'use client'
import React from 'react'
import Link from 'next/link'
import { ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { getUriWithOrg } from '@services/config/config'
import type { DepartmentProgram, TargetStatus } from '@services/mka/goals'
import { TONE_CLASS } from '@components/mka/compliance/badges'
import { fmtPct, quarterEndText, quarterLabel } from './format'
import { targetChipLabel } from './logic'
import { Tooltip, TooltipContent, TooltipTrigger } from '@components/ui/tooltip'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'
import { Panel } from '@/design'

const stateTone = (state: string) =>
  state === 'behind' || state === 'pace_behind'
    ? TONE_CLASS.amber.chip
    : state === 'on_track' || state === 'pace_ahead'
      ? TONE_CLASS.green.chip
      : TONE_CLASS.slate.chip

const chipBase =
  'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset'

function paceHelp(t: TargetStatus, term: string): string {
  if (t.state === 'no_data')
    return `No figure yet to compare with the Q${t.quarter} target.`
  const end = quarterEndText(term, t.quarter)
  return `Compares today's figure with where it should be to reach the Q${t.quarter} target${end ? ` by ${end}` : ''}. The expected path is a straight line from the start of the MKA year on 1 November.`
}

export function ProgramCard({
  program,
  orgslug,
  canWrite = false,
  currentQuarter = null,
}: {
  program: DepartmentProgram
  orgslug: string
  /** Whether the viewer may edit this department's programs. */
  canWrite?: boolean
  /** Quarter (1-4) of today when the page shows the current term; null for a past term. */
  currentQuarter?: number | null
}) {
  const h = program.headline
  const settings = (hash: string) =>
    getUriWithOrg(
      orgslug,
      `/dash/goals/${encodeURIComponent(program.program_uuid)}/settings#${hash}`
    )
  const inlineLink =
    'relative z-10 rounded-sm text-sm font-medium text-gray-800 underline underline-offset-2 hover:text-gray-950 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring'
  return (
    <li className="min-w-0">
      <Panel className="relative flex h-full flex-col p-4 transition-shadow focus-within:ring-2 focus-within:ring-ring hover:shadow-lg sm:p-5">
        <h3 className="min-w-0 text-base font-bold text-gray-900">
          <Link
            href={getUriWithOrg(
              orgslug,
              `/dash/goals/${encodeURIComponent(program.program_uuid)}`
            )}
            className="after:absolute after:inset-0 after:content-[''] focus-visible:outline-hidden"
          >
            {program.name}
          </Link>
        </h3>
        {program.courses.length > 0 ? (
          <p
            className="mt-1 truncate text-sm text-gray-500"
            title={program.courses.map((c) => c.name).join(', ')}
          >
            {program.courses.length === 1 ? 'Course' : 'Courses'}:{' '}
            {program.courses.map((c) => c.name).join(', ')}
          </p>
        ) : null}
        {program.objective ? (
          <p className="mt-1 line-clamp-2 text-sm text-gray-600">
            {program.objective}
          </p>
        ) : canWrite ? (
          <p className="mt-1">
            <Link href={settings('details')} className={inlineLink}>
              Add an objective
            </Link>
          </p>
        ) : null}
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
            </div>
            <div>
              <dt className="text-xs font-medium text-gray-500">
                Average progress
              </dt>
              <dd className="mt-0.5 text-2xl font-bold tabular-nums text-gray-900">
                {fmtPct(h.m4)}
              </dd>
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
                className="relative z-10"
              >
                <Tooltip>
                  <TooltipTrigger asChild>
                    <span
                      tabIndex={0}
                      className={cn(
                        chipBase,
                        'cursor-help focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                        stateTone(t.state)
                      )}
                    >
                      {targetChipLabel(t)}
                    </span>
                  </TooltipTrigger>
                  <TooltipContent className={`${PORTAL_PRIVACY_CLASSES} max-w-xs`}>
                    {paceHelp(t, program.term)}
                  </TooltipContent>
                </Tooltip>
              </li>
            ))}
          </ul>
        ) : currentQuarter != null && h && !program.first_snapshot_pending ? (
          canWrite ? (
            <p className="mt-4">
              <Link href={settings('targets')} className={inlineLink}>
                Set Q{currentQuarter} targets
              </Link>
            </p>
          ) : (
            <p className="mt-4 text-sm text-gray-500">
              No targets this quarter
            </p>
          )
        ) : null}
        {program.last_quarter && program.last_quarter_targets.length > 0 ? (
          <div className="mt-4">
            <p className="text-xs font-medium text-gray-500">
              {quarterLabel(program.last_quarter)} result
            </p>
            <ul
              className="mt-1.5 flex flex-wrap gap-1.5"
              aria-label={`${quarterLabel(program.last_quarter)} result`}
            >
              {program.last_quarter_targets.map((t, i) => (
                <li
                  key={`${t.metric}-${t.milestone_id ?? t.assignment_id ?? ''}-${i}`}
                  className={cn(chipBase, stateTone(t.state))}
                >
                  {targetChipLabel(t)}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {h && !program.first_snapshot_pending ? (
          <p className="mt-4 text-xs text-gray-500">As of {h.snapshot_date}</p>
        ) : null}
        <span className="mt-auto inline-flex items-center gap-1 pt-3 text-sm font-medium text-gray-800">
          Open report
          <ArrowRight aria-hidden="true" className="size-4" />
        </span>
      </Panel>
    </li>
  )
}
