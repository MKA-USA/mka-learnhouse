import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/** Member-wide course reports and the member-wide course list (`/mka/members/report`, `/mka/members/courses`). Access control is server-side only. */

export type MemberReportState = 'not_claimed' | 'not_started' | 'in_progress' | 'completed'
export const REPORT_STATES: { id: MemberReportState; label: string }[] = [
  { id: 'not_claimed', label: 'Not signed up' },
  { id: 'not_started', label: 'Not started' },
  { id: 'in_progress', label: 'In progress' },
  { id: 'completed', label: 'Completed' },
]

export type ReportBucket = Record<MemberReportState, number> & { total: number; claim_rate: number }
export type ReportMajlis = ReportBucket & { region: string; majlis: string }
export type ReportRegion = ReportBucket & { region: string }

/** Identity fields shrink as the viewer's scope widens; the API decides which are present (majlis Qaid: all; regional
 *  Qaid: first name, last initial, AMC ID; national / department: first name, AMC ID). */
export type ReportRow = {
  member_id: number
  state: MemberReportState
  steps_done: number
  steps_total: number
  majlis: string
  region: string
  first_name?: string
  last_name?: string
  last_initial?: string
  amc_id?: string | null
  email?: string | null
  claimed?: boolean
}

export type ReportLesson = {
  activity_uuid: string
  name: string
  chapter: string
  completed: number
  /** Completed / every active roster member in the viewer's scope (claimed or not). */
  completion_rate: number
  by_region: Record<string, number>
  by_majlis: Record<string, number>
}

export type MemberReport = {
  course: { course_uuid: string; name: string; lessons_total: number }
  rollup: { overall: ReportBucket; by_region: ReportRegion[]; by_majlis: ReportMajlis[] }
  lessons: ReportLesson[]
  rows: ReportRow[]
}

/** The name as far as the API revealed it ("Ali Khan", "Ali K.", or "Ali"). */
export const reportRowName = (r: ReportRow) =>
  [r.first_name, r.last_name ?? r.last_initial].filter(Boolean).join(' ').trim() || 'Unnamed member'

export type MemberCourse = { course_uuid: string; name: string; department: string | null }

export class MemberReportError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'MemberReportError'
    this.status = status
  }
}

const base = () => `${getAPIUrl()}mka/members`

async function send<T>(method: 'GET' | 'PUT', url: string, body: unknown, token: string): Promise<T> {
  const res = await fetch(url, RequestBodyWithAuthHeader(method, body, method === 'GET' ? { revalidate: 0 } : null, token))
  if (!res.ok) throw new MemberReportError(res.status, `Request failed (${res.status})`)
  return (await res.json()) as T
}

export const getMemberReport = (orgSlug: string, courseUuid: string, token: string) =>
  send<MemberReport>('GET', `${base()}/report?${new URLSearchParams({ org_slug: orgSlug, course_uuid: courseUuid })}`, null, token)

/** The member-wide courses the viewer may report on. */
export const listReportCourses = (orgSlug: string, token: string) =>
  send<MemberCourse[]>('GET', `${base()}/report/courses?${new URLSearchParams({ org_slug: orgSlug })}`, null, token)

/** Admin only (403 otherwise). */
export const listMemberCourses = (orgSlug: string, token: string) =>
  send<MemberCourse[]>('GET', `${base()}/courses?${new URLSearchParams({ org_slug: orgSlug })}`, null, token)

/** Admin only. Replaces the whole list. */
export const setMemberCourses = (
  orgSlug: string,
  courses: { course_uuid: string; department: string | null }[],
  token: string
) => send<MemberCourse[]>('PUT', `${base()}/courses?${new URLSearchParams({ org_slug: orgSlug })}`, courses, token)

/** Department keys as the identity rules and the Scope filter use them. */
export const DEPARTMENT_OPTIONS: { key: string; name: string }[] = [
  ['aitmad', 'Aitmad'], ['tabligh', 'Tabligh'], ['tarbiyyat', 'Tarbiyyat'], ['maal', 'Maal'],
  ['sanat_o_tijarat', 'Sanat-o-Tijarat'], ['sehat_e_jismani', 'Sehat-e-Jismani'], ['ishaat', 'Ishaat'],
  ['khidmat_e_khalq', 'Khidmat-e-Khalq'], ['tahrik_e_jadid', 'Tahrik-e-Jadid'], ['tajneed', 'Tajneed'],
  ['taleem', 'Taleem'], ['nau_mubaeen', 'Nau Mubaeen'], ['amoomi', 'Amoomi'], ['amoor_e_tuluba', 'Amoor-e-Tuluba'],
  ['waqar_e_amal', 'Waqar-e-Amal'], ['mohasib', 'Mohasib'], ['rishta_nata', 'Rishta Nata'], ['wasiyyat', 'Wasiyyat'],
  ['waqf_e_nau', 'Waqf-e-Nau'], ['new_immigrants', 'New Immigrants'], ['atfal', 'Atfal'],
].map(([key, name]) => ({ key, name }))

export const pct = (rate: number) => `${Math.round(rate * 1000) / 10}%`
