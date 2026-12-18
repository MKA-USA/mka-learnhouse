import type {
  GoalGroup,
  GoalSummary,
  SourceKind,
  TargetInput,
  TargetMetric,
  TargetStatus,
  GoalTarget,
} from '@services/mka/goals'
import {
  fmtCount,
  fmtPct,
  quarterMonths,
  quarterOfDate,
  statusLabel,
} from './format'

/** Local calendar date as YYYY-MM-DD (the as-of picker's `max`, and quarterOptions' `today`). */
export function todayLocal(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

export type MetricKey = 'm1' | 'm2' | 'm3' | 'm4' | 'm5'

export function findTarget(
  targets: TargetStatus[],
  metric: TargetMetric,
  milestoneId: number | null = null
): TargetStatus | undefined {
  return targets.find(
    (t) =>
      t.metric === metric && (metric !== 'M1' || t.milestone_id === milestoneId)
  )
}

const sign = (n: number) => (n > 0 ? '+' : n < 0 ? '−' : '')

/** "Target 40.0% · On track · gap +2.5". M3 is a lesson count, the rest are percentages. */
export function targetLine(t: TargetStatus): string {
  const fmt = (v: number) => (t.metric === 'M3' ? fmtCount(v) : fmtPct(v))
  const gap =
    t.gap == null ? '' : ` · gap ${sign(t.gap)}${Math.abs(t.gap).toFixed(1)}`
  return `Target ${fmt(t.target)} · ${statusLabel(t.state)}${gap}`
}

/** Chip text for a current-quarter target on a program card. */
export function targetChipLabel(t: TargetStatus): string {
  return `${METRIC_NAMES[t.metric]}: ${statusLabel(t.state)}`
}

export const METRIC_NAMES: Record<TargetMetric, string> = {
  M1: 'Reached milestone',
  M2: 'Completed',
  M3: 'Lessons completed',
  M4: 'Average progress',
  M5: 'Average score',
  M5p: 'Passed',
}

export type RegionNode = { region: GoalSummary; majalis: GoalSummary[] }

/** Region rows (group=region) with their majlis rows (group=majlis) attached by region name. */
export function buildRegionTree(
  regions: GoalSummary[],
  majalis: GoalSummary[]
): RegionNode[] {
  const byRegion = new Map<string, GoalSummary[]>()
  for (const m of majalis) {
    const key = m.region ?? ''
    byRegion.set(key, [...(byRegion.get(key) ?? []), m])
  }
  return regions.map((r) => ({
    region: r,
    majalis: byRegion.get(r.region ?? '') ?? [],
  }))
}

export type SortKey =
  'name' | 'roster' | 'not_claimed' | 'm1' | 'm2' | 'm4' | 'm5' | 'gap'
export type SortDir = 'asc' | 'desc'

export function rowName(s: GoalSummary): string {
  return s.majlis ?? s.region ?? ''
}

export function gapToTarget(
  m2: number | null,
  target: number | null
): number | null {
  if (m2 == null || target == null) return null
  return Math.round((m2 - target) * 10) / 10
}

export function sortValue(
  s: GoalSummary,
  key: SortKey,
  milestoneId: number | null,
  m2Target: number | null
): string | number | null {
  switch (key) {
    case 'name':
      return rowName(s).toLowerCase()
    case 'roster':
      return s.roster
    case 'not_claimed':
      return s.not_claimed
    case 'm1':
      return milestoneId == null ? null : (s.m1[String(milestoneId)] ?? null)
    case 'm2':
      return s.m2
    case 'm4':
      return s.m4
    case 'm5':
      return s.m5
    case 'gap':
      return gapToTarget(s.m2, m2Target)
  }
}

/** Stable sort; empty values (null) always sort last, whichever the direction. */
export function sortSummaries<T extends GoalSummary>(
  rows: T[],
  key: SortKey,
  dir: SortDir,
  milestoneId: number | null,
  m2Target: number | null
): T[] {
  const mult = dir === 'asc' ? 1 : -1
  return rows
    .map((r, i) => ({ r, i, v: sortValue(r, key, milestoneId, m2Target) }))
    .sort((a, b) => {
      if (a.v == null && b.v == null) return a.i - b.i
      if (a.v == null) return 1
      if (b.v == null) return -1
      const c = a.v < b.v ? -1 : a.v > b.v ? 1 : 0
      return c !== 0 ? c * mult : a.i - b.i
    })
    .map((x) => x.r)
}

export function distinctSources(
  sources: Record<string, SourceKind>
): SourceKind[] {
  return Array.from(new Set(Object.values(sources)))
}

export const hasNotRecorded = (sources: Record<string, SourceKind>) =>
  Object.values(sources).includes('not_recorded')

export const GROUP_LABELS: Record<GoalGroup, string> = {
  national: 'National',
  region: 'Regions',
  majlis: 'Majalis',
}

/** M2 / M4 / M1 value of one summary (the chart's metric toggle). */
export function chartValue(
  s: GoalSummary,
  metric: 'm1' | 'm2' | 'm4',
  milestoneId: number | null
): number | null {
  if (metric === 'm1')
    return milestoneId == null ? null : (s.m1[String(milestoneId)] ?? null)
  return s[metric]
}

export type ChartRow = {
  label: string
  [series: string]: string | number | null
}

/** One row per series point; national plus up to `maxRegions` regions (the first ones seen, alphabetical). */
export function buildChartData(
  points: {
    label: string
    national: GoalSummary
    by_region: GoalSummary[]
  }[],
  metric: 'm1' | 'm2' | 'm4',
  milestoneId: number | null,
  maxRegions = 8
): { rows: ChartRow[]; regions: string[] } {
  const names = Array.from(
    new Set(points.flatMap((p) => p.by_region.map((r) => r.region ?? '')))
  )
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b))
    .slice(0, maxRegions)
  const rows = points.map((p) => {
    const row: ChartRow = {
      label: p.label,
      National: chartValue(p.national, metric, milestoneId),
    }
    for (const n of names) {
      const r = p.by_region.find((x) => x.region === n)
      row[n] = r ? chartValue(r, metric, milestoneId) : null
    }
    return row
  })
  return { rows, regions: names }
}

// ---- targets grid ------------------------------------------------------------------------------

export type CellKey = string
/** `Q<quarter>|<metric>|<milestone or assessment id or ''>` */
export const cellKey = (
  quarter: number,
  metric: TargetMetric,
  id: number | null = null
): CellKey => `${quarter}|${metric}|${id ?? ''}`

export function targetsToCells(targets: GoalTarget[]): Record<CellKey, string> {
  const out: Record<CellKey, string> = {}
  for (const t of targets) {
    out[
      cellKey(
        t.quarter,
        t.metric,
        t.metric === 'M1'
          ? t.milestone_id
          : t.metric === 'M5p'
            ? t.assignment_id
            : null
      )
    ] = String(t.value)
  }
  return out
}

/** Blank cells are dropped; anything else must be a finite number (NaN is rejected by returning an error). */
export function cellsToTargets(
  cells: Record<CellKey, string>
): { ok: true; targets: TargetInput[] } | { ok: false; error: string } {
  const targets: TargetInput[] = []
  for (const [key, raw] of Object.entries(cells)) {
    const text = raw.trim()
    if (text === '') continue
    const value = Number(text)
    if (!Number.isFinite(value) || value < 0)
      return { ok: false, error: 'Targets must be numbers of 0 or more.' }
    const [q, metric, id] = key.split('|')
    const t: TargetInput = {
      quarter: Number(q),
      metric: metric as TargetMetric,
      value,
    }
    if (metric === 'M1') t.milestone_id = Number(id)
    if (metric === 'M5p') t.assignment_id = Number(id)
    targets.push(t)
  }
  return { ok: true, targets }
}

export function moveItem<T>(list: T[], from: number, to: number): T[] {
  if (to < 0 || to >= list.length || from === to) return list
  const next = list.slice()
  const [x] = next.splice(from, 1)
  next.splice(to, 0, x)
  return next
}

/** Term string ("2026-27") of a YYYY-MM-DD date: the MKA year starts 1 November. */
export function termOf(today: string): string {
  const y = Number(today.slice(0, 4))
  const m = Number(today.slice(5, 7))
  const start = m >= 11 ? y : y - 1
  return `${start}-${String((start + 1) % 100).padStart(2, '0')}`
}

/** The term before `term` ("2026-27" -> "2025-26"). */
export function previousTerm(term: string): string {
  const start = Number(term.slice(0, 4)) - 1
  return `${start}-${String((start + 1) % 100).padStart(2, '0')}`
}

/** Terms the department home offers: the current term and the one before it (the yearly Q4 result is read there). */
export function termChoices(today: string): string[] {
  const current = termOf(today)
  return [current, previousTerm(current)]
}

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '')
export const sameDepartment = (a: string, b: string) => norm(a) === norm(b)

// ---- targets with context ----------------------------------------------------------------------

/** Column header of one targets column: says what is counted. */
export function columnLabel(metric: TargetMetric, name?: string): string {
  switch (metric) {
    case 'M1':
      return `Reached: ${name ?? ''}`
    case 'M2':
      return 'Completed the program'
    case 'M3':
      return 'Lessons completed (total)'
    case 'M4':
      return 'Average progress'
    case 'M5':
      return 'Average score'
    case 'M5p':
      return `Passed: ${name ?? ''}`
  }
}

/** Figure of one metric in a summary (m1 / m5p are keyed by milestone / assessment id); null when there is none. */
export function summaryValue(
  s: GoalSummary | null | undefined,
  metric: TargetMetric,
  id: number | null
): number | null {
  if (!s) return null
  switch (metric) {
    case 'M1':
      return id == null ? null : (s.m1[String(id)] ?? null)
    case 'M2':
      return s.m2
    case 'M3':
      return s.m3
    case 'M4':
      return s.m4
    case 'M5':
      return s.m5
    case 'M5p':
      return id == null ? null : (s.m5p[String(id)] ?? null)
  }
}

/** A figure formatted like the report: a count for lessons, a percentage otherwise, "–" when there is none. */
export function fmtMetricValue(
  metric: TargetMetric,
  v: number | null | undefined
): string {
  if (v == null || Number.isNaN(v)) return '–'
  return metric === 'M3' ? fmtCount(v) : fmtPct(v)
}

/**
 * Metrics whose percentage divides by the whole roster (see summarize() in goals_metrics.py: completed, progress,
 * milestone reached and assessment passed all use roster as the denominator). Average score divides by scored members
 * only, and lessons completed is a count, so neither has a sign-up ceiling.
 */
export const ROSTER_BASED_METRICS: readonly TargetMetric[] = [
  'M1',
  'M2',
  'M4',
  'M5p',
]

/** Share of the roster that is signed up, as a percentage rounded to one decimal; null with an empty roster. */
export function signedUpShare(claimed: number, roster: number): number | null {
  if (roster <= 0) return null
  return Math.round((claimed / roster) * 1000) / 10
}

/** Context line above the targets grid; null with an empty roster. */
export function targetsContextLine(
  claimed: number,
  roster: number,
  hasAverageScore = false
): string | null {
  const share = signedUpShare(claimed, roster)
  if (share == null) return null
  const base = `Percentages count all ${fmtCount(roster)} members in your area, signed up or not. ${fmtCount(claimed)} (${fmtPct(share)}) are signed up so far.`
  return hasAverageScore
    ? `${base} Average score is the exception: it counts only members with a score.`
    : base
}

/** True once a quarter-end date (YYYY-MM-DD) is before today's UTC date, matching the server's closure rule. */
export function quarterClosed(quarterEnd: string, todayUtc: string): boolean {
  return quarterEnd < todayUtc
}

/** Non-blocking warning for a target above the signed-up share; null when fine, blank, or not roster-based. */
export function ceilingWarning(
  metric: TargetMetric,
  raw: string,
  claimed: number,
  roster: number
): string | null {
  if (!ROSTER_BASED_METRICS.includes(metric)) return null
  const share = signedUpShare(claimed, roster)
  const text = raw.trim()
  if (share == null || text === '') return null
  const value = Number(text)
  if (!Number.isFinite(value) || value <= share) return null
  return `Above the ${fmtPct(share)} who are signed up today. Reaching it needs more members to sign up.`
}

/** Short inline form of the sign-up warning (the full sentence goes in a tooltip and the accessible description). */
export function ceilingWarningShort(claimed: number, roster: number): string {
  const share = signedUpShare(claimed, roster)
  return share == null ? '' : `Above the ${fmtPct(share)} signed up`
}

// ---- setup checklist ---------------------------------------------------------------------------

export type SetupStep = {
  key: 'objective' | 'courses' | 'milestones' | 'targets'
  label: string
  /** DOM id of the settings card the step links to. */
  anchor: string
  done: boolean
  required: boolean
}

export type SetupState = {
  steps: SetupStep[]
  requiredDone: number
  requiredTotal: number
  complete: boolean
}

/**
 * The setup checklist of a program. `today` is a YYYY-MM-DD date (the API's UTC day). The targets step names the
 * current quarter when the program is in the current term, and otherwise asks for any target.
 */
export function setupChecklist(input: {
  objective: string | null
  courseCount: number
  milestoneCount: number
  targets: { quarter: number }[]
  term: string
  today: string
}): SetupState {
  const current = input.term === termOf(input.today)
  const q = quarterOfDate(input.today)
  const steps: SetupStep[] = [
    {
      key: 'objective',
      label: 'Write an objective',
      anchor: 'details',
      done: !!input.objective && input.objective.trim() !== '',
      required: true,
    },
    {
      key: 'courses',
      label: 'Choose courses',
      anchor: 'courses',
      done: input.courseCount >= 1,
      required: true,
    },
    {
      key: 'milestones',
      label: 'Add milestones (optional)',
      anchor: 'milestones',
      done: input.milestoneCount >= 1,
      required: false,
    },
    {
      key: 'targets',
      label: current
        ? `Set targets for Q${q} (${quarterMonths(q)})`
        : 'Set targets',
      anchor: 'targets',
      done: current
        ? input.targets.some((t) => t.quarter === q)
        : input.targets.length > 0,
      required: true,
    },
  ]
  const required = steps.filter((s) => s.required)
  const requiredDone = required.filter((s) => s.done).length
  return {
    steps,
    requiredDone,
    requiredTotal: required.length,
    complete: requiredDone === required.length,
  }
}
