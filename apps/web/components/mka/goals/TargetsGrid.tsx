'use client'
import React, { useState } from 'react'
import { Alert, AlertDescription } from '@components/ui/alert'
import { Button } from '@components/ui/button'
import { Input } from '@components/ui/input'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@components/ui/table'
import {
  GoalsApiError,
  type GoalAssessment,
  type GoalSummary,
  type GoalTarget,
  type SeriesPoint,
  type TargetInput,
  type TargetMetric,
} from '@services/mka/goals'
import { quarterMonths } from './format'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@components/ui/tooltip'
import {
  ceilingWarning,
  ceilingWarningShort,
  cellKey,
  cellsToTargets,
  columnLabel,
  fmtMetricValue,
  summaryValue,
  targetsContextLine,
  quarterClosed,
  targetsToCells,
  type CellKey,
} from './logic'

/** Current figures that give the grid context. `failed` shows one muted line; the grid works without them. */
export type TargetsFigures = {
  national: GoalSummary | null
  points: SeriesPoint[]
  failed: boolean
}

type Col = {
  metric: TargetMetric
  id: number | null
  label: string
  unit: '%' | 'lessons'
}

export function TargetsGrid({
  targets,
  milestones,
  assessments,
  figures,
  onSave,
}: {
  targets: GoalTarget[]
  milestones: { id: number; name: string }[]
  assessments: GoalAssessment[]
  figures?: TargetsFigures
  onSave: (_targets: TargetInput[]) => Promise<void>
}) {
  const [cells, setCells] = useState<Record<CellKey, string>>(() =>
    targetsToCells(targets)
  )
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [saving, setSaving] = useState(false)

  const cols: Col[] = [
    ...milestones.map((m) => ({
      metric: 'M1' as const,
      id: m.id,
      label: columnLabel('M1', m.name),
      unit: '%' as const,
    })),
    { metric: 'M2', id: null, label: columnLabel('M2'), unit: '%' },
    { metric: 'M3', id: null, label: columnLabel('M3'), unit: 'lessons' },
    { metric: 'M4', id: null, label: columnLabel('M4'), unit: '%' },
    ...(assessments.length > 0
      ? [
          {
            metric: 'M5' as const,
            id: null,
            label: columnLabel('M5'),
            unit: '%' as const,
          },
          ...assessments.map((a) => ({
            metric: 'M5p' as const,
            id: a.id,
            label: columnLabel('M5p', a.name),
            unit: '%' as const,
          })),
        ]
      : []),
  ]

  const save = async () => {
    const parsed = cellsToTargets(cells)
    if (!parsed.ok) {
      setError(parsed.error)
      return
    }
    setSaving(true)
    setError(null)
    setSaved(false)
    try {
      await onSave(parsed.targets)
      setSaved(true)
    } catch (e) {
      setError(
        e instanceof GoalsApiError && e.detail
          ? e.detail
          : "Couldn't save targets. Try again."
      )
    } finally {
      setSaving(false)
    }
  }

  const national = figures?.national ?? null
  const contextLine = national
    ? targetsContextLine(
        national.claimed,
        national.roster,
        cols.some((c) => c.metric === 'M5')
      )
    : null
  // /series includes a quarter point on its last day; show a result only once the quarter has closed (server rule).
  const todayUtc = new Date().toISOString().slice(0, 10)
  const closed = (q: number) => {
    const p = figures?.points.find((x) => x.label === `Q${q}`)
    return p && quarterClosed(p.as_of, todayUtc) ? p.national : null
  }

  // Settings has no TooltipProvider above it (DepartmentHome and ProgramReport bring their own), so the grid brings one.
  return (
    <TooltipProvider>
      <div className="space-y-3">
        {contextLine ? (
          <p className="text-sm text-gray-600">{contextLine}</p>
        ) : null}
        {figures?.failed ? (
          <p className="text-sm text-gray-500">
            Current figures couldn&apos;t load.
          </p>
        ) : null}
        <div className="overflow-x-auto">
          <Table>
            <caption className="sr-only">
              Targets by quarter. Quarters follow the MKA year, which starts in
              November: Q1 is Nov–Jan, Q2 is Feb–Apr, Q3 is May–Jul and Q4 is
              Aug–Oct. Percentages are 0–100; lessons completed is a count.
              Leave a cell blank for no target.
            </caption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Quarter</TableHead>
                {cols.map((c) => (
                  <TableHead
                    key={`${c.metric}-${c.id ?? ''}`}
                    scope="col"
                    className="min-w-28"
                  >
                    {c.label}
                    <span className="block text-xs font-normal text-gray-400">
                      {c.unit === '%' ? '%' : 'lessons'}
                    </span>
                    {national ? (
                      <span className="block text-xs font-normal text-gray-500">
                        Now:{' '}
                        {fmtMetricValue(
                          c.metric,
                          summaryValue(national, c.metric, c.id)
                        )}
                      </span>
                    ) : null}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {[1, 2, 3, 4].map((q) => (
                <TableRow key={q}>
                  <TableHead scope="row" className="font-medium text-gray-900">
                    Q{q}
                    <span className="block text-xs font-normal text-gray-500">
                      {quarterMonths(q as 1 | 2 | 3 | 4)}
                    </span>
                  </TableHead>
                  {cols.map((c) => {
                    const key = cellKey(q, c.metric, c.id)
                    const warnId = `warn-${q}-${c.metric}-${c.id ?? 'all'}`
                    const warning = national
                      ? ceilingWarning(
                          c.metric,
                          cells[key] ?? '',
                          national.claimed,
                          national.roster
                        )
                      : null
                    const result = summaryValue(closed(q), c.metric, c.id)
                    return (
                      <TableCell key={key}>
                        <Input
                          type="number"
                          inputMode="decimal"
                          min={0}
                          max={c.unit === '%' ? 100 : undefined}
                          step="any"
                          aria-label={`Q${q} target: ${c.label}`}
                          value={cells[key] ?? ''}
                          onChange={(e) => {
                            setSaved(false)
                            setCells((s) => ({ ...s, [key]: e.target.value }))
                          }}
                          aria-describedby={warning ? warnId : undefined}
                          className="h-8 w-24"
                        />
                        {result != null ? (
                          <span className="mt-1 block text-xs text-gray-500">
                            Result: {fmtMetricValue(c.metric, result)}
                          </span>
                        ) : null}
                        {warning && national ? (
                          <>
                            <span id={warnId} className="sr-only">
                              {warning}
                            </span>
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <span
                                  tabIndex={0}
                                  className="mt-1 block w-fit cursor-help rounded-sm text-xs text-amber-700 underline decoration-dotted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                  {ceilingWarningShort(
                                    national.claimed,
                                    national.roster
                                  )}
                                </span>
                              </TooltipTrigger>
                              <TooltipContent className={`max-w-xs ${PORTAL_PRIVACY_CLASSES}`}>
                                {warning}
                              </TooltipContent>
                            </Tooltip>
                          </>
                        ) : null}
                      </TableCell>
                    )
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        {error ? (
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}
        <div className="flex items-center gap-3">
          <Button onClick={() => void save()} disabled={saving}>
            {saving ? 'Saving…' : 'Save targets'}
          </Button>
          {saved ? (
            <span role="status" className="text-sm text-gray-600">
              Targets saved.
            </span>
          ) : null}
        </div>
      </div>
    </TooltipProvider>
  )
}
