import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/** Qaid approval queue + unclaimed list + admin link/unlink (`/mka/members`). Access control is server-side only. */

export type MemberState = 'unclaimed' | 'pending' | 'linked'

export type MemberClaim = {
  id: number
  account_name: string
  account_email: string
  created_at: string
  last_name_matches: boolean
}

export type MemberRow = {
  id: number
  first_name: string
  last_name: string
  majlis: string
  region: string
  state: MemberState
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

async function send<T>(method: 'GET' | 'POST', url: string, body: unknown, token: string): Promise<T> {
  const res = await fetch(url, RequestBodyWithAuthHeader(method, body, method === 'GET' ? { revalidate: 0 } : null, token))
  if (!res.ok) throw new MemberQueueError(res.status, `Request failed (${res.status})`)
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
export function mintClaimLink(memberId: number, token: string): Promise<{ url: string; expires_at: string }> {
  return send('POST', `${base()}/${memberId}/claim-link`, null, token)
}

export const approveClaim = (claimId: number, token: string) =>
  send<{ status: string }>('POST', `${base()}/claims/${claimId}/approve`, null, token)

export const rejectClaim = (claimId: number, token: string) =>
  send<{ status: string }>('POST', `${base()}/claims/${claimId}/reject`, {}, token)

export const adminLinkMember = (memberId: number, userId: number | string, token: string) =>
  send<{ status: string }>('POST', `${base()}/${memberId}/link`, { user_id: Number(userId) }, token)

export const adminUnlinkMember = (memberId: number, token: string) =>
  send<{ status: string }>('POST', `${base()}/${memberId}/unlink`, null, token)

export const memberName = (m: Pick<MemberRow, 'first_name' | 'last_name'>) =>
  `${m.first_name} ${m.last_name}`.trim() || 'Unnamed member'
