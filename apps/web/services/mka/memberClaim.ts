import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

export type RedeemOutcome = 'submitted' | 'office_account'

/**
 * Redeem a Qaid claim link. The server answers `{ status: 'submitted' }` for EVERY outcome (linked, expired,
 * wrong account, already used ...), so the UI can only ever show one neutral message. The one exception is
 * `office_account`: the signed-in account is an office account (the link stays unused, whatever the token).
 */
export async function redeemMemberClaimLink(token: string, accessToken: string): Promise<RedeemOutcome> {
  const res = await fetch(
    `${getAPIUrl()}mka/members/claim/redeem`,
    RequestBodyWithAuthHeader('POST', { token }, null, accessToken)
  )
  if (!res.ok) throw new Error(`claim redeem failed (${res.status})`)
  const body = await res.json().catch(() => ({}))
  return body?.status === 'office_account' ? 'office_account' : 'submitted'
}
