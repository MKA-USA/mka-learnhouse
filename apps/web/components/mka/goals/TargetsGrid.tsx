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
  type GoalTarget,
  type TargetInput,
  type TargetMetric,
} from '@services/mka/goals'
import { quarterMonths } from './format'
import { cellKey, cellsToTargets, targetsToCells, type CellKey } from './logic'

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
  onSave,
}: {
  targets: GoalTarget[]
  milestones: { id: number; name: string }[]
  assessments: GoalAssessment[]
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
      label: `Reached: ${m.name}`,
      unit: '%' as const,
    })),
    { metric: 'M2', id: null, label: 'Completed', unit: '%' },
    { metric: 'M3', id: null, label: 'Lessons completed', unit: 'lessons' },
    { metric: 'M4', id: null, label: 'Average progress', unit: '%' },
    ...(assessments.length > 0
      ? [
          {
            metric: 'M5' as const,
            id: null,
            label: 'Average score',
            unit: '%' as const,
          },
          ...assessments.map((a) => ({
            metric: 'M5p' as const,
            id: a.id,
            label: `Passed: ${a.name}`,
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

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <Table>
          <caption className="sr-only">
            Targets by quarter. Quarters follow the MKA year, which starts in
            November: Q1 is Nov–Jan, Q2 is Feb–Apr, Q3 is May–Jul and Q4 is
            Aug–Oct. Percentages are 0–100; lessons completed is a count. Leave
            a cell blank for no target.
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
                        className="h-8 w-24"
                      />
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
  )
}
