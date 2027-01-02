// MKA fork: course campaigns (`/mka/campaigns`, router: apps/api/src/routers/mka_campaigns.py).

export type CampaignStatus = 'draft' | 'pending_approval' | 'active' | 'paused' | 'finished' | 'cancelled'
export type CampaignSchedule = 'ramp' | 'weekly' | 'once'
export type CampaignPeople = { departments: string[]; levels: string[]; roles: string[] }

/** `department` is set for a national department head, who drafts for that department only. */
export type CampaignAccess = { can_view: boolean; is_admin: boolean; view_all: boolean; department: string | null }

export type CampaignContent = {
  name: string
  subject: string
  intro: string
  course_ids: number[]
  people: CampaignPeople
  schedule: CampaignSchedule
  escalation_emails: string[]
  escalation_dates: string[]
}

export type Campaign = CampaignContent & {
  campaign_uuid: string
  status: CampaignStatus
  department: string | null
  review_note: string | null
  version: number
  approved_audience: number | null
  launched_on: string | null
  created_at: string
  updated_at: string
  courses: { course_id: number; course_uuid: string; name: string; due_on: string }[]
  /** Chosen courses that stopped being published, required or dated: they are left out of the email. */
  unusable_course_ids: number[]
  /** Everyone the campaign covers, finished people included. Null once the campaign has ended. */
  audience_count: number | null
  to_email_count: number | null
  finished_count: number | null
  /** Day of the next daily run that emails somebody. */
  next_send: string | null
  /** `test`: every email goes to one test address. `off`: nothing goes out. */
  sending: 'on' | 'test' | 'off'
}

export type CampaignCourse = {
  course_id: number
  course_uuid: string
  name: string
  due_on: string
  image_url: string | null
  /** The course needs a sign-off that learners can't reach yet, so nobody can finish it. */
  signoff_unpublished: boolean
}

export type CampaignPreview = {
  audience_count: number
  to_email_count: number
  sample_html: string | null
  sample_subject: string | null
  message?: string | null
}

export type PersonGroup = 'never_signed_in' | 'not_started' | 'in_progress' | 'finished'

export type OutstandingCourse = {
  course_id: number
  title: string
  due_on: string
  status: 'not_started' | 'in_progress' | 'signoff_needed' | 'finished'
  lessons_done: number
  lessons_total: number
}

export type OutstandingPerson = {
  user_id: number
  email: string
  role_title: string | null
  department: string | null
  signed_in: boolean
  group: PersonGroup
  courses: OutstandingCourse[]
}

export type SendRow = {
  kind: 'campaign' | 'campaign_escalation'
  email: string
  status: string
  error: string | null
  test_mode: boolean
  created_at: string
  sent_at: string | null
}

export type CampaignResults = {
  total: number
  counts: Record<PersonGroup, number>
  outstanding: OutstandingPerson[]
  history: SendRow[]
  history_totals: Record<string, number>
  history_truncated: boolean
}

/** One batch of today's run. Counts are people, except `escalations` (updates to leaders), `paused`, `finished` and `errors` (campaigns). */
export type SendNowResult = {
  sent: number
  failed: number
  /** Due and not tried yet: call again. */
  remaining: number
  escalations: number
  paused: number
  finished: number
  errors: number
  already_handled: number
  /** A send failed earlier today; the next day's run tries again. */
  failed_today: number
  /** Skipped because the address failed too often. */
  left_out: number
  /** Started but never confirmed, or being sent by another run. */
  unconfirmed: number
  /** Campaigns with a course they can no longer email about. */
  broken_courses: number
  sending_off: string | null
  /** Every email goes to the test address. */
  test_mode: boolean
  stop_reason: string | null
}
