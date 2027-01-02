// MKA fork — pure logic for CourseAudiencePanel (payload, preview copy, validation). No React, no I/O.
import type {
  AudiencePreview,
  CourseAudienceBody,
  CourseAudienceKind,
  CourseAudienceMode,
  CourseAudienceState,
  CustomRule,
  RawOptions,
} from '@services/mka/courseAudience'

export type Draft = { audience: CourseAudienceKind; mode: CourseAudienceMode; rule: CustomRule }
export type Option = { key: string; label: string }
export type NormalizedOptions = { departments: Option[]; levels: Option[]; roles: Option[] }

export const EMPTY_RULE: CustomRule = { departments: [], levels: [], roles: [] }
export const DEFAULT_DRAFT: Draft = { audience: 'officeholders', mode: 'optin', rule: EMPTY_RULE }

const uniq = (xs: string[]) => Array.from(new Set(xs.filter((x) => typeof x === 'string' && x.length > 0)))

export function draftFromState(state: CourseAudienceState | null | undefined): Draft | null {
  if (!state || state.audience === null) return null
  const r = state.rule ?? {}
  return {
    audience: state.audience,
    mode: state.mode,
    rule: { departments: uniq(r.departments ?? []), levels: uniq(r.levels ?? []), roles: uniq(r.roles ?? []) },
  }
}

/** Request body for preview/PUT. Non-custom audiences always send an empty rule. */
export function buildPayload(d: Draft): CourseAudienceBody {
  if (d.audience !== 'custom') return { audience: d.audience, mode: d.mode, rule: {} }
  const rule: Partial<CustomRule> = {}
  const departments = uniq(d.rule.departments)
  const levels = uniq(d.rule.levels)
  const roles = uniq(d.rule.roles)
  if (departments.length) rule.departments = departments
  if (levels.length) rule.levels = levels
  if (roles.length) rule.roles = roles
  return { audience: 'custom', mode: d.mode, rule }
}

/** A custom audience with no filter would silently equal "all office holders", so require at least one value. */
export function validateDraft(d: Draft): string | null {
  if (d.audience !== 'custom') return null
  const p = buildPayload(d).rule
  if (!p.departments && !p.levels && !p.roles) return 'Pick at least one department, level or role.'
  return null
}

export function toggleValue(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value]
}

export function draftsEqual(a: Draft | null, b: Draft | null): boolean {
  if (!a || !b) return a === b
  return JSON.stringify(buildPayload(a)) === JSON.stringify(buildPayload(b))
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

export function previewText(p: AudiencePreview, mode: CourseAudienceMode): string {
  const people = plural(p.matched_count, 'person matches', 'people match')
  if (mode === 'required') return `${people} · ${p.would_enroll} will be enrolled now`
  return `${people} · nobody is enrolled automatically`
}

export function sampleText(p: AudiencePreview): string {
  const names = p.sample.slice(0, 10).map((s) => s.name || s.email).filter(Boolean)
  if (!names.length) return ''
  const extra = p.matched_count - names.length
  return extra > 0 ? `${names.join(', ')} and ${extra} more` : names.join(', ')
}

export function manualGroupsText(n: number | undefined): string {
  if (!n) return ''
  return `${n} manually linked ${n === 1 ? 'group also restricts' : 'groups also restrict'} access`
}

/** Required saves are blocked until the preview loaded, so the confirm always shows a real count. */
export function canSave(d: Draft, previewLoaded: boolean, dirtyOrNew: boolean): boolean {
  if (validateDraft(d)) return false
  if (!dirtyOrNew) return false
  return d.mode === 'required' ? previewLoaded : true
}

/** Confirmation is only needed when saving will enroll people right now. */
export function needsEnrollConfirm(d: Draft, _p?: AudiencePreview | null): boolean {
  return d.mode === 'required'
}

export function confirmText(p: AudiencePreview): string {
  return `Enroll ${plural(p.would_enroll, 'person', 'people')} now?`
}

export function resultText(r: { enrolled: number; memberships_added: number; memberships_removed: number; matched_count: number; enroll_queued?: number }): string {
  const parts = [`${r.matched_count} matched`]
  if (r.enrolled) parts.push(`${r.enrolled} enrolled`)
  if (r.enroll_queued) parts.push(`${r.enroll_queued} enrollments queued`)
  if (r.memberships_added) parts.push(`${r.memberships_added} given access`)
  if (r.memberships_removed) parts.push(`${r.memberships_removed} access removed`)
  return `Audience saved: ${parts.join(', ')}.`
}

/** Due-date block for the SAVED state; null = hidden (only required audiences have a date). */
export function dueView(state: CourseAudienceState | null | undefined): { dueOn: string | null; canSet: boolean } | null {
  if (!state || state.audience === null || state.mode !== 'required') return null
  return { dueOn: state.due_on ?? null, canSet: state.can_set_due ?? false }
}

export const DUE_LOSS_TEXT = "This course's due date will be deleted, and campaigns will stop emailing people about it."

/** Whether saving deletes a saved due date; ``nextMode`` null removes the audience. */
export function losesDueDate(dueOn: string | null | undefined, nextMode: CourseAudienceMode | null): boolean {
  return !!dueOn && nextMode !== 'required'
}

/** The viewer's local calendar date as YYYY-MM-DD. */
export function localDay(d: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** Both arguments are YYYY-MM-DD, compared as whole days in UTC so no timezone can shift them. */
export function dueText(dueOn: string | null, today: string): string {
  if (!dueOn) return 'No due date'
  const due = Date.parse(`${dueOn}T00:00:00Z`)
  const days = Math.round((due - Date.parse(`${today}T00:00:00Z`)) / 86_400_000)
  if (days === 0) return 'Due today'
  const date = new Date(due).toLocaleDateString('en-US', { timeZone: 'UTC', month: 'long', day: 'numeric', year: 'numeric' })
  return days < 0 ? `Was due ${date}` : `Due ${date} (${plural(days, 'day', 'days')} left)`
}

const titleCase = (k: string) => k.replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())

function normList(xs: unknown[] | undefined, labelKeys: string[]): Option[] {
  const out: Option[] = []
  for (const x of xs ?? []) {
    if (typeof x === 'string') out.push({ key: x, label: titleCase(x) })
    else if (x && typeof x === 'object') {
      const o = x as Record<string, unknown>
      const key = String(o.key ?? o.value ?? '')
      if (!key) continue
      const label = labelKeys.map((k) => o[k]).find((v) => typeof v === 'string' && v) as string | undefined
      out.push({ key, label: label ?? titleCase(key) })
    }
  }
  return out
}

/** Accepts both [{key, name|label|title}] and plain string arrays. */
export function normalizeOptions(raw: RawOptions | null | undefined): NormalizedOptions {
  return {
    departments: normList(raw?.departments, ['name', 'label', 'title']),
    levels: normList(raw?.levels, ['label', 'name', 'title']),
    roles: normList(raw?.roles, ['title', 'label', 'name']),
  }
}
