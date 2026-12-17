import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/**
 * Redeem a Qaid claim link. The server answers `{ status: 'submitted' }` for EVERY outcome (linked, expired,
 * wrong account, already used ...), so the UI can only ever show one neutral message.
 */
export async function redeemMemberClaimLink(token: string, accessToken: string): Promise<void> {
  const res = await fetch(
    `${getAPIUrl()}mka/members/claim/redeem`,
    RequestBodyWithAuthHeader('POST', { token }, null, accessToken)
  )
  if (!res.ok) throw new Error(`claim redeem failed (${res.status})`)
}
