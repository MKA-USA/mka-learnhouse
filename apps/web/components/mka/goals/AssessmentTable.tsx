'use client'
import React from 'react'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@components/ui/table'
import type { GoalSummary, ProgramReport } from '@services/mka/goals'
import { fmtPct } from './format'

export function AssessmentTable({
  assessments,
  national,
}: {
  assessments: ProgramReport['assessments']
  national: GoalSummary
}) {
  return (
    <section
      aria-labelledby="assess-title"
      className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
    >
      <h2 id="assess-title" className="mb-2 text-base font-bold text-gray-900">
        Assessments
      </h2>
      <Table>
        <caption className="sr-only">
          Share of members who passed each graded assessment
        </caption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Assessment</TableHead>
            <TableHead scope="col" className="text-end">
              Pass mark
            </TableHead>
            <TableHead scope="col" className="text-end">
              Passed
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {assessments.map((a) => (
            <TableRow key={a.id}>
              <TableHead scope="row" className="font-medium text-gray-900">
                {a.name}
              </TableHead>
              <TableCell className="text-end tabular-nums">
                {a.pass_threshold}%
              </TableCell>
              <TableCell className="text-end tabular-nums">
                {fmtPct(national.m5p[String(a.id)] ?? null)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  )
}
