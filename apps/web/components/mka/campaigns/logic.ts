// MKA fork: pure logic for the Campaigns screens. No React, no I/O.
import { CampaignsApiError } from '@services/mka/campaigns'
import type {
  Campaign,
  CampaignAccess,
  CampaignContent,
  CampaignPeople,
  CampaignSchedule,
  CampaignStatus,
  OutstandingCourse,
  OutstandingPerson,
  PersonGroup,
  SendNowResult,
} from '@services/mka/campaigns.types'
import type { NormalizedOptions, Option } from '@components/mka/course-audience/logic'

export const MAX_COURSES = 8
const RECIPIENT_DOMAIN = '@mkausa.org'

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

// ---- status and actions -------------------------------------------------------------------------

const STATUS_LABELS: Record<CampaignStatus, string> = {
  draft: 'Draft',
  pending_approval: 'Waiting for approval',
  active: 'Active',
  paused: 'Paused',
  finished: 'Finished',
  cancelled: 'Cancelled',
}
export const statusLabel = (s: CampaignStatus) => STATUS_LABELS[s]

export type CampaignAction =
  'edit' | 'preview' | 'test' | 'submit' | 'launch' | 'return' | 'send_now' | 'pause' | 'resume' | 'cancel'

const ADMIN_STEPS: Partial<Record<CampaignStatus, CampaignAction[]>> = {
  draft: ['launch', 'cancel'],
  pending_approval: ['launch', 'return', 'cancel'],
  active: ['send_now', 'pause', 'cancel'],
  paused: ['resume', 'cancel'],
}

/** What to offer. The server decides again on every call. */
export function allowedActions(c: Pick<Campaign, 'status' | 'department'>, access: CampaignAccess): CampaignAction[] {
  const steps = ADMIN_STEPS[c.status]
  if (!steps) return []
  if (access.is_admin) return ['edit', 'preview', 'test', ...steps]
  if (!access.department || access.department !== c.department) return []
  return ['edit', 'preview', 'test', ...(c.status === 'draft' ? (['submit'] as const) : [])]
}

const GROUPS: { title: string; statuses: CampaignStatus[] }[] = [
  { title: 'Waiting for approval', statuses: ['pending_approval'] },
  { title: 'Running', statuses: ['active', 'paused'] },
  { title: 'Drafts', statuses: ['draft'] },
  { title: 'Ended', statuses: ['finished', 'cancelled'] },
]
export const groupCampaigns = (campaigns: Campaign[]) =>
  GROUPS.map((g) => ({ title: g.title, items: campaigns.filter((c) => g.statuses.includes(c.status)) })).filter((g) => g.items.length)

// ---- words --------------------------------------------------------------------------------------

const utc = (day: string) => Date.parse(`${day}T00:00:00Z`)

/** "Sun, Jan 31" for a YYYY-MM-DD day, with no timezone shift. */
export const dayText = (day: string) =>
  new Date(utc(day)).toLocaleDateString('en-US', { timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric' })

export function nextSendText(c: Pick<Campaign, 'status' | 'next_send' | 'sending'>, today: string): string {
  if (c.status === 'paused') return 'Paused'
  if (c.status !== 'active') return 'Not scheduled'
  if (c.sending === 'off') return 'Email is off'
  if (!c.next_send) return 'No more sends'
  const days = Math.round((utc(c.next_send) - utc(today)) / 86_400_000)
  return days === 0 ? 'Today' : days === 1 ? 'Tomorrow' : dayText(c.next_send)
}

export const launchText = (people: number, courses: number) =>
  `Email ${plural(people, 'person', 'people')} about ${plural(courses, 'course', 'courses')}?`

export function labelOf(options: Option[] | undefined, key: string): string {
  return options?.find((o) => o.key === key)?.label ?? key.replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
}

export function peopleText(p: CampaignPeople, options: NormalizedOptions | undefined): string {
  const parts = (['levels', 'departments', 'roles'] as const)
    .map((k) => p[k].map((v) => labelOf(options?.[k], v)).join(', '))
    .filter(Boolean)
  return parts.length ? parts.join(' · ') : 'Everyone these courses are required for'
}

export const GROUP_LABELS: Record<PersonGroup, string> = {
  never_signed_in: 'Never signed in',
  not_started: 'Not started',
  in_progress: 'In progress',
  finished: 'Finished',
}

export function progressText(c: Pick<OutstandingCourse, 'status' | 'lessons_done' | 'lessons_total'>): string {
  if (c.status === 'not_started') return 'Not started'
  if (c.status === 'signoff_needed') return 'Needs sign-off'
  if (c.status === 'finished') return 'Finished'
  return `${c.lessons_done} of ${plural(c.lessons_total, 'lesson', 'lessons')}`
}

export function errorText(e: unknown): string {
  if (!(e instanceof CampaignsApiError)) return 'We could not reach Ilm. Check your connection and try again.'
  if (e.code === 'count_changed') return 'The list of people changed. Check the new count.'
  if (e.detail && e.status < 500) return e.detail
  return 'Something went wrong on our side. Please try again.'
}

// ---- the form -----------------------------------------------------------------------------------

export const SCHEDULES: { value: CampaignSchedule; label: string; hint: string }[] = [
  { value: 'ramp', label: 'Build up to the due date', hint: 'After launch, then Tuesdays and Fridays, every other day from 10 days out, and daily for the last 4 days.' },
  { value: 'weekly', label: 'Weekly', hint: 'After launch, then every Tuesday, plus the day before and the due date.' },
  { value: 'once', label: 'Once', hint: 'One email, with the next daily run after launch.' },
]

/** `escalation` holds the leaders' addresses as typed. */
export type CampaignForm = Omit<CampaignContent, 'escalation_emails'> & { escalation: string }

export const emptyForm = (): CampaignForm => ({
  name: '',
  subject: 'Your required courses on Ilm',
  intro: '',
  course_ids: [],
  people: { departments: [], levels: [], roles: [] },
  schedule: 'ramp',
  escalation: '',
  escalation_dates: [],
})

export const formFrom = (c: CampaignContent): CampaignForm => ({
  name: c.name,
  subject: c.subject,
  intro: c.intro,
  course_ids: c.course_ids,
  people: c.people,
  schedule: c.schedule,
  escalation: c.escalation_emails.join(', '),
  escalation_dates: c.escalation_dates,
})

export const parseEmails = (text: string): string[] =>
  Array.from(new Set(text.split(/[\s,;]+/).map((e) => e.trim().toLowerCase()).filter(Boolean)))

export function payloadFrom(f: CampaignForm): CampaignContent {
  const { escalation, escalation_dates, ...rest } = f
  return {
    ...rest,
    name: f.name.trim(),
    subject: f.subject.trim(),
    intro: f.intro.trim(),
    escalation_emails: parseEmails(escalation),
    escalation_dates: Array.from(new Set(escalation_dates.filter(Boolean))).sort(),
  }
}

/** A failed background refresh must not replace a page that already has data, unless access is gone. */
export const blockingError = (q: { error: unknown; data?: unknown }): unknown =>
  q.error && (!q.data || (q.error instanceof CampaignsApiError && (q.error.status === 403 || q.error.status === 404))) ? q.error : null

export const formsEqual = (a: CampaignForm, b: CampaignForm) => JSON.stringify(payloadFrom(a)) === JSON.stringify(payloadFrom(b))

export type FormErrors = Partial<Record<'name' | 'subject' | 'course_ids' | 'escalation', string>>

export function validateForm(f: CampaignForm): FormErrors {
  const p = payloadFrom(f)
  const errors: FormErrors = {}
  if (!p.name) errors.name = 'Give the campaign a name.'
  if (!p.subject) errors.subject = 'Write a subject line.'
  if (!p.course_ids.length) errors.course_ids = 'Choose at least one course.'
  else if (p.course_ids.length > MAX_COURSES) errors.course_ids = `Choose up to ${MAX_COURSES} courses.`
  const outside = p.escalation_emails.filter((e) => !/^[^@\s]+@/.test(e) || !e.endsWith(RECIPIENT_DOMAIN))
  if (outside.length) errors.escalation = `Use ${RECIPIENT_DOMAIN} addresses only. Check: ${outside.join(', ')}`
  else if (p.escalation_dates.length && !p.escalation_emails.length) errors.escalation = 'Say who gets the update, or remove the dates.'
  return errors
}

// ---- results ------------------------------------------------------------------------------------

export function filterOutstanding<T extends Pick<OutstandingPerson, 'email' | 'role_title' | 'department' | 'group'> & { courses: { title: string }[] }>(
  rows: T[], query: string, group: PersonGroup | '',
): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  return rows.filter((r) => {
    if (group && r.group !== group) return false
    const text = [r.email, r.role_title, r.department, ...r.courses.map((c) => c.title)].join(' ').toLowerCase()
    return words.every((w) => text.includes(w))
  })
}

const LIMITS = ['send_cap_reached', 'time_budget_reached']
const ADDED = ['sent', 'failed', 'escalations', 'paused', 'finished'] as const

/** Each call sends one capped batch. Repeat while there is more to do and the last call sent something. */
export async function sendUntilDone(step: () => Promise<SendNowResult>): Promise<SendNowResult> {
  let total: SendNowResult | null = null
  for (;;) {
    let r: SendNowResult
    try {
      r = await step()
    } catch (e) {
      throw Object.assign(e as Error, { sentBefore: total ? total.sent + total.escalations : 0 })
    }
    const next = { ...r }
    if (total) for (const k of ADDED) next[k] += total[k]
    // The later call counts this loop's own failures as "failed today" already.
    if (total) next.failed_today = Math.max(0, r.failed_today - total.failed)
    total = next
    const more = r.remaining > 0 || LIMITS.includes(r.stop_reason ?? '')
    if (!more || r.sent + r.escalations <= 0) return total
  }
}

/** What to tell the admin. `ok` only when nobody who is due was missed. */
export function sendSummary(r: SendNowResult): { ok: boolean; text: string } {
  const failed = r.failed + r.failed_today
  const done = [
    r.sent ? `${plural(r.sent, 'email', 'emails')} sent.` : '',
    r.escalations ? `${plural(r.escalations, 'update', 'updates')} to leaders sent.` : '',
  ]
  const missed = [
    r.broken_courses ? 'A course in this campaign can no longer be emailed about. Fix the course or take it out of the campaign.' : '',
    r.paused ? 'The campaign paused itself because many more people match than were approved. Check the number, then resume.' : '',
    failed ? `${failed} failed today. Ilm tries them again tomorrow.` : '',
    r.left_out ? `${r.left_out} skipped because their address keeps failing. See Emails sent.` : '',
    r.unconfirmed ? `${r.unconfirmed} not confirmed. They may be going out right now.` : '',
    r.remaining || LIMITS.includes(r.stop_reason ?? '') ? `${r.remaining ? `${r.remaining} still waiting` : 'Some updates to leaders are still waiting'}. Press Send now again.` : '',
    r.errors ? 'Part of this could not be processed. Try again in a few minutes.' : '',
  ].filter(Boolean)
  const text = [...done, ...missed].filter(Boolean).join(' ')
  if (text) return { ok: !missed.length, text }
  return { ok: true, text: r.already_handled ? 'Everyone due today has already been emailed.' : 'Nobody else is due an email today.' }
}
