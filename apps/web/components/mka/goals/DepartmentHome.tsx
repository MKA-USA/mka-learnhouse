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
import { useComplianceScopeQuery } from '@services/mka/compliance'
import { scopeKind } from '@components/mka/compliance/format'
import type { GoalDepartment } from '@services/mka/goals'
import { useDepartments } from './hooks'
import { sameDepartment } from './logic'
import { NewProgramDialog } from './NewProgramDialog'
import { ProgramCard } from './ProgramCard'
import { GoalsErrorState, GoalsFrame, PageLoading } from './states'

const ALL = '__all__'
const titleCase = (s: string) =>
  s.replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())

export default function DepartmentHome({ orgslug }: { orgslug: string }) {
  const q = useDepartments(orgslug)
  const scopeQ = useComplianceScopeQuery(null)
  const kind = scopeKind(scopeQ.data)
  const filter = scopeQ.data?.filter ?? null
  const [dept, setDept] = useState(ALL)

  const canWrite = (department: string) =>
    kind === 'all' ||
    (kind === 'filtered' &&
      filter?.field === 'department' &&
      sameDepartment(filter.value, department))

  // A department head with no programs yet still gets their own (empty) section.
  let sections: GoalDepartment[] = q.data ?? []
  if (
    q.data &&
    kind === 'filtered' &&
    filter?.field === 'department' &&
    !sections.some((s) => sameDepartment(s.department, filter.value))
  ) {
    sections = [
      ...sections,
      {
        department: filter.value,
        department_name: titleCase(filter.value),
        programs: [],
      },
    ]
  }
  const shown =
    dept === ALL ? sections : sections.filter((s) => s.department === dept)
  const showPicker = kind === 'all' && sections.length > 1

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
        Programs group a department&apos;s member-wide courses so you can track
        them by quarter. They appear here once an admin chooses member-wide
        courses for a department.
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
              {canWrite(s.department) ? (
                <NewProgramDialog
                  orgslug={orgslug}
                  department={s.department}
                  departmentName={s.department_name}
                />
              ) : null}
            </div>
            {s.programs.length === 0 ? (
              <p className="rounded-xl bg-white p-5 text-sm text-gray-500 nice-shadow">
                No programs yet. Programs group a department&apos;s member-wide
                courses so you can track them by quarter.
                {canWrite(s.department) ? ' Use New program to start one.' : ''}
              </p>
            ) : (
              <ul className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                {s.programs.map((p) => (
                  <ProgramCard
                    key={p.program_uuid}
                    program={p}
                    orgslug={orgslug}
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
          showPicker ? (
            <Select value={dept} onValueChange={setDept}>
              <SelectTrigger
                aria-label="Department"
                className="h-9 w-56 bg-white"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>All departments</SelectItem>
                {sections.map((s) => (
                  <SelectItem key={s.department} value={s.department}>
                    {s.department_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : null
        }
        busy={q.isFetching}
      >
        {body}
      </GoalsFrame>
    </TooltipProvider>
  )
}
