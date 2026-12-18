'use client'
import React, { useState } from 'react'
import { StateCard } from '@components/mka/compliance/states'
import { Target } from 'lucide-react'
import { TooltipProvider } from '@components/ui/tooltip'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@components/ui/select'
import type { GoalDepartment } from '@services/mka/goals'
import { useDepartments } from './hooks'
import { fmtTerm, MEMBER_COURSES_HELP, quarterOfDate } from './format'
import { termChoices, todayLocal } from './logic'
import { MemberCoursesLink } from './MemberCoursesLink'
import { NewProgramDialog } from './NewProgramDialog'
import { ProgramCard } from './ProgramCard'
import { GoalsErrorState, GoalsFrame, PageLoading } from './states'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'

const ALL = '__all__'

export default function DepartmentHome({ orgslug }: { orgslug: string }) {
  const today = todayLocal()
  const terms = termChoices(today)
  // The API decides quarters on the UTC date; use the same clock so the card names the API's quarter.
  const currentQuarter = quarterOfDate(new Date().toISOString().slice(0, 10))
  // null = the server's current term; only the previous term is sent explicitly.
  const [term, setTerm] = useState<string | null>(null)
  const q = useDepartments(orgslug, term)
  const [dept, setDept] = useState(ALL)
  const sections: GoalDepartment[] = q.data ?? []
  const shown =
    dept === ALL ? sections : sections.filter((s) => s.department === dept)
  const showPicker = sections.length > 1

  let body: React.ReactNode
  if (q.isPending) body = <PageLoading />
  else if (q.error)
    body = <GoalsErrorState error={q.error} onRetry={() => void q.refetch()} />
  else if (sections.length === 0)
    body = (
      <StateCard
        icon={<Target className="size-5" aria-hidden="true" />}
        title="No programs yet"
        role="status"
      >
        {MEMBER_COURSES_HELP}
      </StateCard>
    )
  else
    body = (
      <div className="space-y-8">
        {shown.map((s) => (
          <section key={s.department} aria-labelledby={`dept-${s.department}`}>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <h2
                id={`dept-${s.department}`}
                className="text-xl font-bold text-gray-900"
              >
                {s.department_name}
              </h2>
              {s.can_write ? (
                <NewProgramDialog
                  orgslug={orgslug}
                  department={s.department}
                  departmentName={s.department_name}
                  canManageMemberCourses={s.can_manage_member_courses}
                />
              ) : null}
            </div>
            {s.programs.length === 0 ? (
              <p className="rounded-xl bg-white p-5 text-sm text-gray-500 nice-shadow">
                No programs yet. {MEMBER_COURSES_HELP}
                {s.can_write
                  ? ' You can also use New program to start one.'
                  : ''}
                <MemberCoursesLink
                  orgslug={orgslug}
                  show={s.can_manage_member_courses}
                />
              </p>
            ) : (
              <ul className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                {s.programs.map((p) => (
                  <ProgramCard
                    key={p.program_uuid}
                    program={p}
                    orgslug={orgslug}
                    canWrite={s.can_write}
                    currentQuarter={term === null ? currentQuarter : null}
                  />
                ))}
              </ul>
            )}
          </section>
        ))}
      </div>
    )

  return (
    <TooltipProvider delayDuration={300}>
      <GoalsFrame
        crumbs={[{ label: 'Department goals', href: '/dash/goals' }]}
        title="Department goals"
        subtitle="Track how members progress through your department's courses, by quarter."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={term ?? terms[0]}
              onValueChange={(v) => setTerm(v === terms[0] ? null : v)}
            >
              <SelectTrigger aria-label="Term" className="h-9 w-48 bg-white">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className={PORTAL_PRIVACY_CLASSES}>
                {terms.map((t) => (
                  <SelectItem key={t} value={t}>
                    {fmtTerm(t)}
                    {t === terms[0] ? ' (current)' : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {showPicker ? (
              <Select value={dept} onValueChange={setDept}>
                <SelectTrigger
                  aria-label="Department"
                  className="h-9 w-56 bg-white"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent className={PORTAL_PRIVACY_CLASSES}>
                  <SelectItem value={ALL}>All departments</SelectItem>
                  {sections.map((s) => (
                    <SelectItem key={s.department} value={s.department}>
                      {s.department_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : null}
          </div>
        }
        busy={q.isFetching}
      >
        {body}
      </GoalsFrame>
    </TooltipProvider>
  )
}
