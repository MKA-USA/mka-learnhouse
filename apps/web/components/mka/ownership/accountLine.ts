/**
 * What the ownership page shows about the linked account (security review M1): the API sends a MASKED email and the
 * first-name initial, never the full email, so the roster owner can recognise the account without it being exposed.
 */
export type OwnershipAccount = { email: string; initial: string }

/** "m***@t***.com (first name starting with U)"; "" when the API sent nothing usable. */
export function accountLine(account: OwnershipAccount | null | undefined): string {
  const email = typeof account?.email === 'string' ? account.email.trim() : ''
  if (!email) return ''
  const initial = typeof account?.initial === 'string' ? account.initial.trim().slice(0, 1) : ''
  return initial ? `${email} (first name starting with ${initial})` : email
}
