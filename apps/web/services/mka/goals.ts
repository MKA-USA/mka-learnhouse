import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/**
 * Department goals (`/mka/goals/*`, router: apps/api/src/routers/mka_goals.py). Aggregates only: no response carries a
 * member row, name, AMC id or email. Access control is server-side only; a refusal is one 403 "Not allowed".
 */

export type GoalGroup = 'national' | 'region' | 'majlis'
export type SourceKind = 'snapshot' | 'reconstructed' | 'not_recorded'
export type TargetMetric = 'M1' | 'M2' | 'M3' | 'M4' | 'M5' | 'M5p'
export type TargetState =
  'on_track' | 'behind' | 'pace_ahead' | 'pace_behind' | 'no_data'

export type GoalProgram = {
  program_uuid: string
  department: string
  term: string
  name: string
  objective: string | null
  auto: boolean
}

/** One aggregate (national, a region or a majlis). `m1` / `m5p` are keyed by milestone / assessment id (as strings). */
export type GoalSummary = {
  roster: number
  claimed: number
  not_claimed: number
  unconfirmed: number
  not_started: number
  in_progress: number
  completed: number
  lesson_count: number
  m1: Record<string, number | null>
  m2: number | null
  m3: number
  m4: number | null
  avg_progress_claimed: number | null
  m5: number | null
  m5_coverage: { scored: number; roster: number }
  m5p: Record<string, number | null>
  /** Present on grouped rows (`group=region|majlis`). */
  region?: string
  majlis?: string
}

export type TargetStatus = {
  quarter: number
  metric: TargetMetric
  milestone_id: number | null
  assignment_id: number | null
  target: number
  actual: number | null
  gap: number | null
  pace: number | null
  state: TargetState
}

export type GoalTarget = {
  quarter: number
  metric: TargetMetric
  milestone_id: number | null
  assignment_id: number | null
  value: number
}

export type GoalMilestone = {
  id: number
  name: string
  anchor_activity_id: number | null
}
export type GoalAssessment = {
  id: number
  name: string
  pass_threshold: number
}

export type DepartmentProgram = {
  program_uuid: string
  name: string
  term: string
  objective: string | null
  headline: {
    m2: number | null
    m4: number | null
    roster: number
    snapshot_date: string
  } | null
  first_snapshot_pending: boolean
  current_targets: TargetStatus[]
  /** The term's most recently closed quarter (1-4), or null while none has closed. */
  last_quarter: number | null
  /** That quarter's targets judged from the snapshot at its end date (closed verdicts; no_data without one). */
  last_quarter_targets: TargetStatus[]
  /** The program's courses in program order. */
  courses: { course_uuid: string; name: string }[]
}
export type GoalDepartment = {
  department: string
  /** Brand Center display name (API `compliance.dept_name`). */
  department_name: string
  /** Whether the viewer may create programs here (`goals_programs.can_write`). */
  can_write: boolean
  /** Whether the viewer may set member-wide courses (the same check as saving them under Compliance, Members). */
  can_manage_member_courses: boolean
  programs: DepartmentProgram[]
}

export type GoalLesson = {
  activity_id: number
  name: string
  chapter_name: string
  course_id: number
  index: number
}

export type ProgramDetail = GoalProgram & {
  courses: { course_uuid: string; name: string }[]
  /** Numeric ids of the program's courses, in program order. */
  course_ids: number[]
  /** Published lessons in program order: exactly the valid milestone anchors. */
  lessons: GoalLesson[]
  lessons_total: number
  milestones: (GoalMilestone & { valid: boolean; anchor_name: string | null })[]
  assessments: GoalAssessment[]
  can_write: boolean
  /** Same flag as on the department section. */
  can_manage_member_courses: boolean
}

export type ProgramReport = {
  program: GoalProgram
  as_of: string
  /** Keys: `m1:<milestone id>`, m2, m3, m4, m5, m5p. */
  sources: Record<string, SourceKind>
  caveats: string[]
  national: GoalSummary
  groups: GoalSummary[]
  lessons_total: number
  milestones: { id: number; name: string; valid: boolean }[]
  assessments: GoalAssessment[]
  targets: TargetStatus[]
}

export type SeriesPoint = {
  /** "Q1".."Q4" or "Today". */
  label: string
  as_of: string
  sources: Record<string, SourceKind>
  national: GoalSummary
  by_region: GoalSummary[]
}
export type ProgramSeries = { points: SeriesPoint[] }

export type ProgramInput = {
  department: string
  term: string
  name: string
  objective?: string | null
  /** Course ids (numbers) of member-wide courses of the program's department. */
  course_ids: number[]
}
export type ProgramPatch = {
  name?: string
  objective?: string
  course_ids?: number[]
}
export type TargetInput = {
  quarter: number
  metric: TargetMetric
  milestone_id?: number | null
  assignment_id?: number | null
  value: number
}

export class GoalsApiError extends Error {
  status: number
  /** The API's `detail` text (e.g. a copy-name clash or the milestone cap), when it sent one. */
  detail: string | null
  constructor(status: number, message: string, detail: string | null = null) {
    super(message)
    this.name = 'GoalsApiError'
    this.status = status
    this.detail = detail
  }
}

export const goalsKeys = {
  all: ['mka-goals'] as const,
  departments: (orgSlug: string, term: string | null = null) =>
    ['mka-goals', 'departments', orgSlug, term] as const,
  program: (orgSlug: string, uuid: string) =>
    ['mka-goals', 'program', orgSlug, uuid] as const,
  report: (
    orgSlug: string,
    uuid: string,
    asOf: string | null,
    group: GoalGroup
  ) => ['mka-goals', 'report', orgSlug, uuid, asOf, group] as const,
  series: (orgSlug: string, uuid: string, term: string | null) =>
    ['mka-goals', 'series', orgSlug, uuid, term] as const,
  targets: (orgSlug: string, uuid: string) =>
    ['mka-goals', 'targets', orgSlug, uuid] as const,
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

const base = () => `${getAPIUrl()}mka/goals`
const seg = (uuid: string) => encodeURIComponent(uuid)
const qs = (
  orgSlug: string,
  extra: Record<string, string | null | undefined> = {}
) => {
  const p = new URLSearchParams({ org_slug: orgSlug })
  for (const [k, v] of Object.entries(extra)) if (v) p.set(k, v)
  return p.toString()
}

async function send<T>(
  method: Method,
  url: string,
  body: unknown,
  token: string
): Promise<T> {
  const init = RequestBodyWithAuthHeader(
    method,
    body,
    method === 'GET' ? { revalidate: 0 } : null,
    token
  )
  // The shared helper only serialises POST/PUT/DELETE bodies; PATCH needs its body too.
  if (method === 'PATCH' && body !== null) init.body = JSON.stringify(body)
  const res = await fetch(url, init)
  if (!res.ok) {
    const payload = await res.json().catch(() => null)
    const detail = typeof payload?.detail === 'string' ? payload.detail : null
    throw new GoalsApiError(
      res.status,
      `Goals request failed (${res.status})`,
      detail
    )
  }
  return (await res.json()) as T
}

// ---- reads ----------------------------------------------------------------------------------
/** `term` (e.g. "2025-26") defaults to the current term on the server. */
export const getGoalDepartments = (
  orgSlug: string,
  token: string,
  term: string | null = null
) =>
  send<GoalDepartment[]>(
    'GET',
    `${base()}/departments?${qs(orgSlug, { term })}`,
    null,
    token
  )

export const getProgram = (orgSlug: string, uuid: string, token: string) =>
  send<ProgramDetail>(
    'GET',
    `${base()}/programs/${seg(uuid)}?${qs(orgSlug)}`,
    null,
    token
  )

/** `asOf` is YYYY-MM-DD (defaults to today on the server; a future date is a 422). `group` defaults to region. */
export const getProgramReport = (
  orgSlug: string,
  uuid: string,
  opts: { asOf?: string | null; group?: GoalGroup },
  token: string
) =>
  send<ProgramReport>(
    'GET',
    `${base()}/programs/${seg(uuid)}/report?${qs(orgSlug, { as_of: opts.asOf, group: opts.group })}`,
    null,
    token
  )

/** `term` must be the program's own term (422 otherwise); omit it to use the program's. */
export const getProgramSeries = (
  orgSlug: string,
  uuid: string,
  term: string | null,
  token: string
) =>
  send<ProgramSeries>(
    'GET',
    `${base()}/programs/${seg(uuid)}/series?${qs(orgSlug, { term })}`,
    null,
    token
  )

export const getTargets = (orgSlug: string, uuid: string, token: string) =>
  send<GoalTarget[]>(
    'GET',
    `${base()}/programs/${seg(uuid)}/targets?${qs(orgSlug)}`,
    null,
    token
  )

/**
 * The CSV endpoint needs the bearer token, so a bare link will not authenticate: use `fetchProgramCsv` to download.
 * This only builds the URL (no request is made).
 */
export const programCsvUrl = (
  orgSlug: string,
  uuid: string,
  opts: { asOf?: string | null; group?: GoalGroup } = {}
) =>
  `${base()}/programs/${seg(uuid)}/report.csv?${qs(orgSlug, { as_of: opts.asOf, group: opts.group })}`

export async function fetchProgramCsv(
  orgSlug: string,
  uuid: string,
  opts: { asOf?: string | null; group?: GoalGroup },
  token: string
): Promise<Blob> {
  const res = await fetch(
    programCsvUrl(orgSlug, uuid, opts),
    RequestBodyWithAuthHeader('GET', null, { revalidate: 0 }, token)
  )
  if (!res.ok)
    throw new GoalsApiError(res.status, `Goals CSV failed (${res.status})`)
  return res.blob()
}

// ---- writes (department head of the program's department, or an admin; everyone else gets 403) ----
export const createProgram = (
  orgSlug: string,
  body: ProgramInput,
  token: string
) => send<GoalProgram>('POST', `${base()}/programs?${qs(orgSlug)}`, body, token)

export const updateProgram = (
  orgSlug: string,
  uuid: string,
  body: ProgramPatch,
  token: string
) =>
  send<GoalProgram>(
    'PATCH',
    `${base()}/programs/${seg(uuid)}?${qs(orgSlug)}`,
    body,
    token
  )

export const deleteProgram = (orgSlug: string, uuid: string, token: string) =>
  send<{ status: string }>(
    'DELETE',
    `${base()}/programs/${seg(uuid)}?${qs(orgSlug)}`,
    null,
    token
  )

/** Copies courses and milestones (not targets) into the next term. 409 when the name already exists there. */
export const copyProgram = (orgSlug: string, uuid: string, token: string) =>
  send<GoalProgram>(
    'POST',
    `${base()}/programs/${seg(uuid)}/copy?${qs(orgSlug)}`,
    null,
    token
  )

export const addMilestone = (
  orgSlug: string,
  uuid: string,
  body: { name: string; anchor_activity_id: number },
  token: string
) =>
  send<GoalMilestone>(
    'POST',
    `${base()}/programs/${seg(uuid)}/milestones?${qs(orgSlug)}`,
    body,
    token
  )

export const renameMilestone = (
  orgSlug: string,
  uuid: string,
  milestoneId: number,
  name: string,
  token: string
) =>
  send<GoalMilestone>(
    'PATCH',
    `${base()}/programs/${seg(uuid)}/milestones/${milestoneId}?${qs(orgSlug)}`,
    { name },
    token
  )

export const deleteMilestone = (
  orgSlug: string,
  uuid: string,
  milestoneId: number,
  token: string
) =>
  send<{ status: string }>(
    'DELETE',
    `${base()}/programs/${seg(uuid)}/milestones/${milestoneId}?${qs(orgSlug)}`,
    null,
    token
  )

/** Replaces the program's whole target set. */
export const putTargets = (
  orgSlug: string,
  uuid: string,
  body: TargetInput[],
  token: string
) =>
  send<GoalTarget[]>(
    'PUT',
    `${base()}/programs/${seg(uuid)}/targets?${qs(orgSlug)}`,
    body,
    token
  )
