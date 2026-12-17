import { getAPIUrl } from '@services/config/config'

/**
 * The roster-email owner's answer to the ownership email (`/mka/members/ownership/{confirm|reject}`). Public: the emailed
 * token is the proof, so no session or auth header is sent. The token travels in the POST body only (never in a query
 * string); `/check` only checks the link, the bare action POST does it.
 */
export type OwnershipAction = 'confirm' | 'reject'

const url = (action: OwnershipAction) => `${getAPIUrl()}mka/members/ownership/${action}`

/** True when the link is still good; false only for an invalid one (HTTP 400); throws for a temporary failure. Never changes anything. */
export async function checkOwnershipLink(action: OwnershipAction, token: string): Promise<boolean> {
  const res = await fetch(`${url(action)}/check`, {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
  if (res.status === 400) return false // the server answers 400 for an invalid, used or expired link
  if (!res.ok) throw new Error(`ownership check failed (${res.status})`) // 429 / 5xx: a temporary failure, not a dead link
  return true
}

/** True when this call confirmed / rejected the link; false for an invalid, used or expired one. */
export async function decideOwnershipLink(action: OwnershipAction, token: string): Promise<boolean> {
  const res = await fetch(url(action), {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
  if (res.status === 400) return false
  if (!res.ok) throw new Error(`ownership ${action} failed (${res.status})`)
  return true
}
