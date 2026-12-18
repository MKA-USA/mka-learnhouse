import { getAPIUrl } from '@services/config/config'
import type { OwnershipAccount } from '@components/mka/ownership/accountLine'

/**
 * The roster-email owner's answer to the ownership email (`/mka/members/ownership/{confirm|reject}`). Public: the emailed
 * token is the proof, so no session or auth header is sent. The token travels in the POST body only (never in a query
 * string); `/check` only checks the link, the bare action POST does it.
 */
export type OwnershipAction = 'confirm' | 'reject'

const url = (action: OwnershipAction) => `${getAPIUrl()}mka/members/ownership/${action}`

/**
 * The linked account (masked email + first-name initial) when the link is still good; `null` only for an invalid one
 * (HTTP 400); throws for a temporary failure. Never changes anything.
 */
export async function checkOwnershipLink(action: OwnershipAction, token: string): Promise<OwnershipAccount | null> {
  const res = await fetch(`${url(action)}/check`, {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
  if (res.status === 400) return null // the server answers 400 for an invalid, used or expired link
  if (!res.ok) throw new Error(`ownership check failed (${res.status})`) // 429 / 5xx: a temporary failure, not a dead link
  const body = (await res.json().catch(() => null)) as { account?: OwnershipAccount } | null
  return body?.account ?? { email: '', initial: '' }
}

export type OwnershipOutcome = 'confirmed' | 'rejected' | 'recorded'

/**
 * What this call did: `confirmed` / `rejected`, or `recorded` (a "yes" on a contested claim: the answer is logged and
 * the Qaid decides); `null` for an invalid, used or expired link.
 */
export async function decideOwnershipLink(action: OwnershipAction, token: string): Promise<OwnershipOutcome | null> {
  const res = await fetch(url(action), {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
  if (res.status === 400) return null
  if (!res.ok) throw new Error(`ownership ${action} failed (${res.status})`)
  const body = (await res.json().catch(() => null)) as { status?: string } | null
  return body?.status === 'recorded' ? 'recorded' : action === 'confirm' ? 'confirmed' : 'rejected'
}
