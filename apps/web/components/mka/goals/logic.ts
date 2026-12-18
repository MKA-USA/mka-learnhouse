import type {
  GoalGroup,
  GoalSummary,
  SourceKind,
  TargetInput,
  TargetMetric,
  TargetStatus,
  GoalTarget,
} from '@services/mka/goals'
import { fmtCount, fmtPct, statusLabel } from './format'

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
export function targetChipLabel(
  t: TargetStatus,
  names: { milestone?: (id: number) => string | undefined } = {}
): string {
  const what =
    t.metric === 'M1'
      ? (t.milestone_id != null && names.milestone?.(t.milestone_id)) ||
        'Milestone'
      : METRIC_NAMES[t.metric]
  return `${what}: ${statusLabel(t.state)}`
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

// ---- lessons (milestone picker) ----------------------------------------------------------------

export type LessonChoice = { id: number; name: string }
export type ChapterChoices = { chapter: string; lessons: LessonChoice[] }

/** Chapters and lessons of one course's metadata (`GET courses/<uuid>/meta`), in course order. */
export function extractLessons(meta: any): ChapterChoices[] {
  const chapters: any[] = Array.isArray(meta?.chapters) ? meta.chapters : []
  return chapters
    .map((c) => ({
      chapter: String(c?.name ?? ''),
      lessons: (Array.isArray(c?.activities) ? c.activities : [])
        .filter((a: any) => typeof a?.id === 'number')
        .map((a: any) => ({ id: a.id as number, name: String(a.name ?? '') })),
    }))
    .filter((c) => c.lessons.length > 0)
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

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '')
export const sameDepartment = (a: string, b: string) => norm(a) === norm(b)
