'use client'
import React, { useMemo, useState } from 'react'
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { ProgramSeries } from '@services/mka/goals'
import { fmtPct, pointLabel } from './format'
import { buildChartData } from './logic'

type Metric = 'm2' | 'm4' | 'm1'
const METRICS: { id: Metric; label: string }[] = [
  { id: 'm2', label: 'Completed' },
  { id: 'm4', label: 'Average progress' },
  { id: 'm1', label: 'Reached milestone' },
]
const COLORS = [
  '#0f766e',
  '#b45309',
  '#6d28d9',
  '#be185d',
  '#1d4ed8',
  '#4d7c0f',
  '#c2410c',
  '#475569',
]

export function SeriesChart({
  series,
  loading = false,
  error = null,
  onRetry,
  milestoneId,
  hasMilestones,
  totalLabel = 'Total',
}: {
  series: ProgramSeries | undefined
  loading?: boolean
  error?: unknown
  onRetry?: () => void
  milestoneId: number | null
  hasMilestones: boolean
  /** Legend and table name for the all-members line ("National" only for a national viewer). */
  totalLabel?: string
}) {
  const [metric, setMetric] = useState<Metric>('m2')
  const metrics = METRICS.filter((m) => m.id !== 'm1' || hasMilestones)
  const data = useMemo(
    () => buildChartData(series?.points ?? [], metric, milestoneId),
    [series, metric, milestoneId]
  )
  const hasValues = data.rows.some((r) =>
    Object.entries(r).some(([k, v]) => k !== 'label' && typeof v === 'number')
  )
  const names = ['National', ...data.regions]
  return (
    <section
      aria-labelledby="series-title"
      className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="series-title" className="text-base font-bold text-gray-900">
          Progress over the term
        </h2>
        <div
          role="group"
          aria-label="Metric"
          className="inline-flex rounded-md ring-1 ring-inset ring-gray-200"
        >
          {metrics.map((m) => (
            <button
              key={m.id}
              type="button"
              aria-pressed={metric === m.id}
              onClick={() => setMetric(m.id)}
              className={
                'px-3 py-1.5 text-sm font-medium first:rounded-s-md last:rounded-e-md focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring ' +
                (metric === m.id
                  ? 'bg-gray-900 text-white'
                  : 'bg-white text-gray-700 hover:bg-gray-50')
              }
            >
              {m.label}
            </button>
          ))}
        </div>
      </div>
      {loading ? (
        <div
          className="mt-4 h-72 animate-pulse rounded-lg bg-gray-100"
          role="status"
          aria-label="Loading chart"
        />
      ) : error ? (
        <div role="alert" className="py-10 text-center text-sm text-gray-600">
          <p>Couldn&apos;t load the chart. Try again.</p>
          {onRetry ? (
            <button
              type="button"
              onClick={onRetry}
              className="mt-3 rounded-md bg-gray-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-gray-800 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
            >
              Try again
            </button>
          ) : null}
        </div>
      ) : !hasValues ? (
        <p className="py-10 text-center text-sm text-gray-500">
          The chart fills in as quarters close.
        </p>
      ) : (
        <>
          <div className="mt-4 h-72" aria-hidden="true">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart
                data={data.rows}
                margin={{ top: 8, right: 16, bottom: 0, left: 0 }}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" />
                <XAxis
                  dataKey="label"
                  tick={{ fontSize: 12 }}
                  tickFormatter={pointLabel}
                />
                <YAxis
                  domain={[0, 100]}
                  unit="%"
                  tick={{ fontSize: 12 }}
                  width={44}
                />
                <Tooltip
                  labelFormatter={(l) => pointLabel(String(l))}
                  formatter={(v) => fmtPct(typeof v === 'number' ? v : null)}
                />
                <Legend />
                {names.map((n, i) => (
                  <Line
                    key={n}
                    type="monotone"
                    dataKey={n}
                    name={n === 'National' ? totalLabel : n}
                    stroke={
                      n === 'National'
                        ? '#111827'
                        : COLORS[(i - 1) % COLORS.length]
                    }
                    strokeWidth={n === 'National' ? 3 : 1.5}
                    strokeDasharray={
                      n === 'National' ? undefined : i % 2 ? undefined : '4 3'
                    }
                    dot={{ r: n === 'National' ? 4 : 2 }}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
          <table className="sr-only">
            <caption>
              {METRICS.find((m) => m.id === metric)?.label} by quarter and
              region
            </caption>
            <thead>
              <tr>
                <th scope="col">Period</th>
                {names.map((n) => (
                  <th key={n} scope="col">
                    {n === 'National' ? totalLabel : n}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r) => (
                <tr key={r.label}>
                  <th scope="row">{pointLabel(r.label)}</th>
                  {names.map((n) => (
                    <td key={n}>
                      {fmtPct(
                        typeof r[n] === 'number' ? (r[n] as number) : null
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  )
}
