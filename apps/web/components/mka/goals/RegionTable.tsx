'use client'
import React, { useMemo, useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import {
  Table,
  TableBody,
  TableCell,
  TableFooter,
  TableHead,
  TableHeader,
  TableRow,
} from '@components/ui/table'
import type { GoalSummary } from '@services/mka/goals'
import { fmtCount, fmtPct } from './format'
import {
  buildRegionTree,
  gapToTarget,
  rowName,
  sortSummaries,
  type SortDir,
  type SortKey,
} from './logic'

export function RegionTable({
  regions,
  majalis,
  national,
  milestoneId,
  m2Target,
  showScores,
  expandAll,
  totalLabel = 'Total',
}: {
  regions: GoalSummary[]
  majalis: GoalSummary[]
  national: GoalSummary
  milestoneId: number | null
  m2Target: number | null
  showScores: boolean
  /** Majalis tab: every region starts open. */
  expandAll: boolean
  /** "National" only when the viewer sees the whole country; a scoped viewer's total is just "Total". */
  totalLabel?: string
}) {
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({
    key: 'name',
    dir: 'asc',
  })
  const [toggled, setToggled] = useState<Set<string>>(new Set())
  const tree = useMemo(
    () => buildRegionTree(regions, majalis),
    [regions, majalis]
  )
  const sorted = useMemo(() => {
    const byName = new Map(tree.map((n) => [n.region.region ?? '', n]))
    return sortSummaries(
      regions,
      sort.key,
      sort.dir,
      milestoneId,
      m2Target
    ).map((r) => ({
      region: r,
      majalis: sortSummaries(
        byName.get(r.region ?? '')?.majalis ?? [],
        sort.key,
        sort.dir,
        milestoneId,
        m2Target
      ),
    }))
  }, [tree, regions, sort, milestoneId, m2Target])
  const isOpen = (name: string) =>
    expandAll ? !toggled.has(name) : toggled.has(name)
  const flip = (name: string) =>
    setToggled((s) => {
      const n = new Set(s)
      if (n.has(name)) n.delete(name)
      else n.add(name)
      return n
    })
  const hasGap = m2Target != null

  const th = (key: SortKey, label: string, numeric = true) => (
    <TableHead
      scope="col"
      aria-sort={
        sort.key === key
          ? sort.dir === 'asc'
            ? 'ascending'
            : 'descending'
          : 'none'
      }
      className={numeric ? 'text-end' : undefined}
    >
      <button
        type="button"
        onClick={() =>
          setSort((s) => ({
            key,
            dir: s.key === key && s.dir === 'asc' ? 'desc' : 'asc',
          }))
        }
        className="inline-flex items-center gap-1 font-medium focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
      >
        {label}
        <span aria-hidden="true" className="text-xs text-gray-400">
          {sort.key === key ? (sort.dir === 'asc' ? '▲' : '▼') : ''}
        </span>
      </button>
    </TableHead>
  )

  const m1 = (s: GoalSummary) =>
    milestoneId == null ? null : (s.m1[String(milestoneId)] ?? null)
  const gap = (s: GoalSummary) => {
    const g = gapToTarget(s.m2, m2Target)
    return g == null
      ? '—'
      : `${g > 0 ? '+' : g < 0 ? '−' : ''}${Math.abs(g).toFixed(1)}`
  }
  const cells = (s: GoalSummary) => (
    <>
      <TableCell className="text-end tabular-nums">
        {fmtCount(s.roster)}
      </TableCell>
      <TableCell className="text-end tabular-nums">
        {fmtCount(s.not_claimed)}
      </TableCell>
      {milestoneId != null ? (
        <TableCell className="text-end tabular-nums">{fmtPct(m1(s))}</TableCell>
      ) : null}
      <TableCell className="text-end tabular-nums">{fmtPct(s.m2)}</TableCell>
      <TableCell className="text-end tabular-nums">{fmtPct(s.m4)}</TableCell>
      {showScores ? (
        <TableCell className="text-end tabular-nums">{fmtPct(s.m5)}</TableCell>
      ) : null}
      {hasGap ? (
        <TableCell className="text-end tabular-nums">{gap(s)}</TableCell>
      ) : null}
    </>
  )

  return (
    <section
      aria-labelledby="regions-title"
      className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
    >
      <h2 id="regions-title" className="mb-2 text-base font-bold text-gray-900">
        By region
      </h2>
      {regions.length === 0 ? (
        <p className="py-6 text-sm text-gray-500">
          No regions to show. Regions appear once roster members in this
          department have a region. Ask an admin to import the member roster.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <Table>
            <caption className="sr-only">
              Progress by region, with each region&apos;s majalis underneath.
              Not signed up means a roster member with no account yet.
            </caption>
            <TableHeader>
              <TableRow>
                {th('name', 'Region', false)}
                {th('roster', 'Members')}
                {th('not_claimed', 'Not signed up')}
                {milestoneId != null ? th('m1', 'Reached milestone') : null}
                {th('m2', 'Completed')}
                {th('m4', 'Average progress')}
                {showScores ? th('m5', 'Average score') : null}
                {hasGap ? th('gap', 'Gap to target') : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {sorted.map(({ region, majalis: kids }) => {
                const name = region.region ?? ''
                const open = isOpen(name)
                return (
                  <React.Fragment key={name}>
                    <TableRow>
                      <TableHead
                        scope="row"
                        className="font-medium text-gray-900"
                      >
                        {kids.length > 0 ? (
                          <button
                            type="button"
                            aria-expanded={open}
                            onClick={() => flip(name)}
                            className="inline-flex items-center gap-1 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                          >
                            {open ? (
                              <ChevronDown
                                aria-hidden="true"
                                className="size-4"
                              />
                            ) : (
                              <ChevronRight
                                aria-hidden="true"
                                className="size-4"
                              />
                            )}
                            {name || 'No region'}
                            <span className="sr-only">
                              {' '}
                              ({kids.length} majalis)
                            </span>
                          </button>
                        ) : (
                          <span className="ps-5">{name || 'No region'}</span>
                        )}
                      </TableHead>
                      {cells(region)}
                    </TableRow>
                    {open
                      ? kids.map((m) => (
                          <TableRow
                            key={`${name}/${rowName(m)}`}
                            className="bg-gray-50/60"
                          >
                            <TableHead
                              scope="row"
                              className="ps-9 font-normal text-gray-700"
                            >
                              {rowName(m)}
                            </TableHead>
                            {cells(m)}
                          </TableRow>
                        ))
                      : null}
                  </React.Fragment>
                )
              })}
            </TableBody>
            <TableFooter>
              <TableRow>
                <TableHead scope="row" className="font-bold text-gray-900">
                  {totalLabel}
                </TableHead>
                {cells(national)}
              </TableRow>
            </TableFooter>
          </Table>
        </div>
      )}
    </section>
  )
}
