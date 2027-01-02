import { useQuery } from '@tanstack/react-query'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { useOrg } from '@components/Contexts/OrgContext'
import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'
import { detailText } from './courseAudience'
import type {
  Campaign,
  CampaignAccess,
  CampaignContent,
  CampaignCourse,
  CampaignPreview,
  CampaignResults,
  SendNowResult,
} from './campaigns.types'

/** Access control is server-side only; the client just words the answers. */
export class CampaignsApiError extends Error {
  status: number
  /** 409 only: stale_version | count_changed | bad_status | sending_off ... */
  code: string | null
  /** The API's own sentence for the user, when it sent one. */
  detail: string | null
  /** count_changed only: the counts as they are now. */
  audienceCount: number | null
  toEmailCount: number | null
  constructor(status: number, code: string | null = null, detail: string | null = null, audienceCount: number | null = null, toEmailCount: number | null = null) {
    super(detail || `Campaigns request failed (${status})`)
    this.name = 'CampaignsApiError'
    this.status = status
    this.code = code
    this.detail = detail
    this.audienceCount = audienceCount
    this.toEmailCount = toEmailCount
  }
}

/** Where a request goes: the org and the signed-in person's token. */
export type CampaignsAuth = { orgId: number; token: string }

const url = (path: string, orgId: number) => `${getAPIUrl()}mka/campaigns/${path}?org_id=${orgId}`
const one = (uuid: string, rest = '') => `${encodeURIComponent(uuid)}${rest}`

async function fetchOk(method: 'GET' | 'POST' | 'PUT', path: string, body: unknown, auth: CampaignsAuth): Promise<Response> {
  const res = await fetch(
    url(path, auth.orgId),
    RequestBodyWithAuthHeader(method, body, method === 'GET' ? { revalidate: 0 } : null, auth.token),
  )
  if (res.ok) return res
  const detail = (await res.json().catch(() => null))?.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    throw new CampaignsApiError(res.status, detail.code ?? null, detail.message ?? null, detail.audience_count ?? null, detail.to_email_count ?? null)
  }
  throw new CampaignsApiError(res.status, null, detailText(detail) || null)
}

const send = async <T>(method: 'GET' | 'POST' | 'PUT', path: string, body: unknown, auth: CampaignsAuth): Promise<T> =>
  (await fetchOk(method, path, body, auth)).json()

export const getCampaignAccess = (a: CampaignsAuth) => send<CampaignAccess>('GET', 'access', null, a)
export const listCampaigns = async (a: CampaignsAuth) => (await send<{ campaigns: Campaign[] }>('GET', '', null, a)).campaigns
export const listCampaignCourses = async (a: CampaignsAuth) =>
  (await send<{ courses: CampaignCourse[] }>('GET', 'courses', null, a)).courses
export const getCampaign = (uuid: string, a: CampaignsAuth) => send<Campaign>('GET', one(uuid), null, a)
export const getCampaignResults = (uuid: string, a: CampaignsAuth) =>
  send<CampaignResults>('GET', one(uuid, '/results'), null, a)
export const getCampaignCsv = async (uuid: string, a: CampaignsAuth) =>
  (await fetchOk('GET', one(uuid, '/results.csv'), null, a)).blob()

/** Writes nothing: counts people and renders the email for a real sample person. */
export const previewCampaign = (content: CampaignContent, campaignUuid: string | null, a: CampaignsAuth) =>
  send<CampaignPreview>('POST', 'preview', { ...content, campaign_uuid: campaignUuid }, a)
export const createCampaign = (content: CampaignContent, a: CampaignsAuth) => send<Campaign>('POST', '', content, a)
export const updateCampaign = (uuid: string, content: CampaignContent, version: number, a: CampaignsAuth) =>
  send<Campaign>('PUT', one(uuid), { ...content, version }, a)

/** One test copy to the caller's own address. */
export const sendCampaignTest = (uuid: string, a: CampaignsAuth) =>
  send<{ status: string; to: string; test_mode: boolean }>('POST', one(uuid, '/test'), {}, a)
/** One capped batch of today's emails; `sendUntilDone` repeats it. */
export const sendCampaignNow = (uuid: string, a: CampaignsAuth) => send<SendNowResult>('POST', one(uuid, '/send-now'), {}, a)

/** `audience` includes people who have finished. */
export type ShownCounts = { audience: number; toEmail: number }

export type VersionStep = 'submit' | 'pause' | 'cancel'
export const stepCampaign = (uuid: string, step: VersionStep, version: number, a: CampaignsAuth) =>
  send<Campaign>('POST', one(uuid, `/${step}`), { version }, a)
export const returnCampaign = (uuid: string, version: number, note: string, a: CampaignsAuth) =>
  send<Campaign>('POST', one(uuid, '/return'), { version, note }, a)
/** The counts the admin was shown; the server refuses if either changed. */
export const confirmCampaign = (uuid: string, step: 'launch' | 'resume', version: number, shown: ShownCounts, a: CampaignsAuth) =>
  send<Campaign>('POST', one(uuid, `/${step}`), { version, expected_count: shown.audience, expected_to_email: shown.toEmail }, a)

// ---- hooks ------------------------------------------------------------------------------------

export const campaignKeys = {
  all: ['mka-campaigns'] as const,
  access: (orgId?: number) => ['mka-campaigns', 'access', orgId] as const,
  courses: (orgId?: number) => ['mka-campaigns', 'courses', orgId] as const,
  list: (orgId?: number) => ['mka-campaigns', 'list', orgId] as const,
  one: (orgId: number | undefined, uuid: string) => ['mka-campaigns', 'one', orgId, uuid] as const,
  results: (orgId: number | undefined, uuid: string) => ['mka-campaigns', 'results', orgId, uuid] as const,
}

/** A 4xx is a final answer (no access, gone). */
const retry = (count: number, e: unknown) => !(e instanceof CampaignsApiError && e.status < 500) && count < 2

export function useCampaignsAuth(): CampaignsAuth | null {
  const session = useLHSession() as { data?: { tokens?: { access_token?: string } } } | null
  const org = useOrg() as { id?: number } | null
  const token = session?.data?.tokens?.access_token
  return token && org?.id ? { orgId: org.id, token } : null
}

function useCampaignsQuery<T>(key: readonly unknown[], auth: CampaignsAuth | null, run: (_auth: CampaignsAuth) => Promise<T>, opts: { enabled?: boolean; staleTime?: number } = {}) {
  return useQuery({
    queryKey: key,
    queryFn: () => run(auth!),
    enabled: !!auth && (opts.enabled ?? true),
    staleTime: opts.staleTime,
    retry,
  })
}

/** Also decides whether the dashboard menus show Campaigns. */
export function useCampaignAccess() {
  const auth = useCampaignsAuth()
  return useCampaignsQuery(campaignKeys.access(auth?.orgId), auth, getCampaignAccess, { staleTime: 5 * 60_000 })
}
export function useCampaignCourses(enabled = true) {
  const auth = useCampaignsAuth()
  return useCampaignsQuery(campaignKeys.courses(auth?.orgId), auth, listCampaignCourses, { enabled })
}
export function useCampaigns(enabled = true) {
  const auth = useCampaignsAuth()
  return useCampaignsQuery(campaignKeys.list(auth?.orgId), auth, listCampaigns, { enabled })
}
export function useCampaign(uuid: string, enabled = true) {
  const auth = useCampaignsAuth()
  return useCampaignsQuery(campaignKeys.one(auth?.orgId, uuid), auth, (a) => getCampaign(uuid, a), { enabled })
}
export function useCampaignResults(uuid: string, enabled = true) {
  const auth = useCampaignsAuth()
  return useCampaignsQuery(campaignKeys.results(auth?.orgId, uuid), auth, (a) => getCampaignResults(uuid, a), { enabled })
}
