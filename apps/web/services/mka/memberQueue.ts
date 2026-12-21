import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/** Qaid approval queue + unclaimed list + admin link/unlink (`/mka/members`). Access control is server-side only. */

export type MemberState = 'unclaimed' | 'pending' | 'linked'

/** Why a claim is waiting: a provisional link to confirm, a contest over one, or a claim with no link at all. */
export type ClaimReason =
  | 'provisional_link'
  | 'contested_provisional'
  | 'last_name_match'
  | 'last_name_mismatch'
  | 'email_unverified'
  | 'amc_conflict'
  | (string & {})

export type MemberClaim = {
  id: number
  /** First name + last initial for regional / national viewers; full name for the majlis Qaid and admins. */
  account_name: string
  /** Only the majlis Qaid and admins get the claimant's email. */
  account_email?: string
  created_at: string
  last_name_matches: boolean
  reason: ClaimReason | null
  /** ISO timestamp (UTC) a provisional link becomes a hard link; null for every other claim. */
  auto_confirms_at: string | null
}

/**
 * Identity depends on the viewer's tier (the server decides, the client renders what is present): the majlis Qaid gets
 * `last_name`; a regional Qaid gets `last_initial`; everybody else gets the first name and AMC ID only.
 */
export type MemberRow = {
  id: number
  first_name: string
  last_name?: string
  last_initial?: string
  amc_id?: string | null
  /** The member's roster email. Only a majlis Qaid gets it, and only on unclaimed / pending rows. */
  email?: string | null
  majlis: string
  region: string
  state: MemberState
  /** On linked rows: 'provisional' (unconfirmed self-claim) or 'confirmed'. */
  link_status?: string | null
  /** True when another account also claims this provisionally linked member: the Qaid decides the dispute first. */
  disputed?: boolean
  owner_not_notified?: boolean
  claim?: MemberClaim
}

export class MemberQueueError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'MemberQueueError'
    this.status = status
  }
}

const base = () => `${getAPIUrl()}mka/members`

async function send<T>(
  method: 'GET' | 'POST',
  url: string,
  body: unknown,
  token: string
): Promise<T> {
  const res = await fetch(
    url,
    RequestBodyWithAuthHeader(
      method,
      body,
      method === 'GET' ? { revalidate: 0 } : null,
      token
    )
  )
  if (!res.ok)
    throw new MemberQueueError(res.status, `Request failed (${res.status})`)
  return (await res.json()) as T
}

export function listMembers(
  orgSlug: string,
  state: MemberState | 'all',
  token: string,
  userId?: number | string
): Promise<MemberRow[]> {
  const qs = new URLSearchParams({ org_slug: orgSlug, state })
  if (userId !== undefined) qs.set('user_id', String(userId))
  return send<MemberRow[]>('GET', `${base()}?${qs}`, null, token)
}

/** Mint a claim link for an unclaimed member; the caller copies `url`. */
export function mintClaimLink(
  memberId: number,
  token: string
): Promise<{ url: string; expires_at: string }> {
  return send('POST', `${base()}/${memberId}/claim-link`, null, token)
}

export const approveClaim = (claimId: number, token: string) =>
  send<{ status: string }>(
    'POST',
    `${base()}/claims/${claimId}/approve`,
    null,
    token
  )

export const rejectClaim = (claimId: number, token: string) =>
  send<{ status: string }>(
    'POST',
    `${base()}/claims/${claimId}/reject`,
    {},
    token
  )

export const adminLinkMember = (
  memberId: number,
  userId: number | string,
  token: string
) =>
  send<{ status: string }>(
    'POST',
    `${base()}/${memberId}/link`,
    { user_id: Number(userId) },
    token
  )

export const adminUnlinkMember = (memberId: number, token: string) =>
  send<{ status: string }>('POST', `${base()}/${memberId}/unlink`, null, token)

export const memberName = (
  m: Pick<MemberRow, 'first_name'> & Partial<Pick<MemberRow, 'last_name' | 'last_initial'>>
) =>
  [m.first_name, m.last_name ?? m.last_initial].filter(Boolean).join(' ') ||
  'Unnamed member'

/** Name plus AMC ID when the viewer's tier shows no last name (admins), so two members stay tellable apart. */
export const memberLabel = (m: MemberRow) =>
  `${memberName(m)}${m.amc_id ? ` (AMC ${m.amc_id})` : ''}`

/** The server sends naive UTC timestamps; show the day in the viewer's locale. */
export const formatDay = (iso: string) =>
  new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : `${iso}Z`).toLocaleDateString(
    undefined,
    { year: 'numeric', month: 'short', day: 'numeric' }
  )
