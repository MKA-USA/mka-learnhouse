import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

export type MkaProfileValues = {
  majlis: string
  mobile: string
  amc_id: string
  tanzeem: string
}

export type MkaProfileFieldErrors = Partial<Record<keyof MkaProfileValues, string>>

export type MkaOptions = {
  majlis: { name: string; region: string }[]
  tanzeem: { value: string; label: string }[]
}

export type MkaProfileStatus =
  | { complete: false }
  | {
      complete: true
      /** null while a membership claim is pending (`claim_status`): the API shows no roster-derived value then. */
      majlis: string | null
      region: string | null
      mobile: string | null
      amc_id: string | null
      tanzeem: string | null
      /** `GET /mka/profile/me` only: "pending" while a membership claim is in flight (a link not yet confirmed, a claim awaiting the Qaid, or a recent attempt). Identical for every outcome. */
      claim_status?: 'pending'
      /** Present only when the save sent an AMC ID; identical for every claim outcome. */
      claim?: 'submitted' | 'office_account'
    }

/** Shown after a save that sent an AMC ID. Never reveals whether the ID exists, is claimed, or matched. */
export const MKA_CLAIM_NEUTRAL_COPY = 'Thanks. We have received your membership details.'

/** Shown when the signed-in account is an office account. Depends on the account only, never on the AMC ID. */
export const MKA_OFFICE_ACCOUNT_COPY = 'This is an office account. Claim your membership from your personal account.'

export const emptyMkaProfile: MkaProfileValues = {
  majlis: '',
  mobile: '',
  amc_id: '',
  tanzeem: '',
}

export class MkaProfileError extends Error {
  status: number
  fields: MkaProfileFieldErrors
  constructor(status: number, message: string, fields: MkaProfileFieldErrors = {}) {
    super(message)
    this.status = status
    this.fields = fields
  }
}

const US_MOBILE = /^(?:\+?1)?([2-9]\d{2})([2-9]\d{2})(\d{4})$/

export function validateMkaProfile(v: MkaProfileValues): MkaProfileFieldErrors {
  const errors: MkaProfileFieldErrors = {}
  if (!v.majlis.trim()) errors.majlis = 'Majlis is required'
  const mobile = v.mobile.trim()
  if (mobile) {
    if (/[A-Za-z]/.test(mobile) || !US_MOBILE.test(mobile.replace(/[\s().-]/g, ''))) {
      errors.mobile = 'Enter a valid US mobile number'
    }
  }
  const amc = v.amc_id.trim()
  if (amc && !/^[0-9]{1,15}$/.test(amc)) errors.amc_id = 'AMC ID must contain digits only'
  return errors
}

/** Body for the API: empty optional strings become null. Never includes region. */
export function mkaValuesToBody(v: MkaProfileValues) {
  return {
    majlis: v.majlis.trim(),
    mobile: v.mobile.trim() || null,
    amc_id: v.amc_id.trim() || null,
    tanzeem: v.tanzeem.trim() || null,
  }
}

type ErrorDetailItem = {
  field?: string
  message?: unknown
  loc?: unknown[]
  msg?: unknown
}

const MKA_FIELD_KEYS: readonly string[] = ['majlis', 'mobile', 'amc_id', 'tanzeem']

/** Shared by parseError and applyMkaServerErrors: backend detail -> per-field errors. */
function parseFieldErrors(status: number, detail: unknown): MkaProfileFieldErrors {
  const fields: MkaProfileFieldErrors = {}
  if (typeof detail === 'string') {
    if (status === 409) fields.amc_id = detail
  } else if (Array.isArray(detail)) {
    for (const d of detail as ErrorDetailItem[]) {
      // our own {field, message} items, or FastAPI's {loc, msg}
      const field = d.field ?? (Array.isArray(d.loc) ? String(d.loc[d.loc.length - 1]) : '')
      const msg = String(d.message ?? d.msg ?? '').replace(/^Value error, /, '')
      if (MKA_FIELD_KEYS.includes(field) && msg) fields[field as keyof MkaProfileValues] = msg
    }
  }
  return fields
}

/**
 * Pin a signup/profile API error onto the matching `mka_profile.<field>` form
 * fields. Returns true if at least one field error was set.
 */
export function applyMkaServerErrors(
  status: number,
  detail: unknown,
  setFieldError: (path: string, message: string) => void
): boolean {
  const entries = Object.entries(parseFieldErrors(status, detail))
  for (const [field, msg] of entries) setFieldError(`mka_profile.${field}`, msg)
  return entries.length > 0
}

async function parseError(res: Response): Promise<MkaProfileError> {
  let detail: unknown = null
  try {
    const body: unknown = await res.json()
    detail = (body as { detail?: unknown } | null)?.detail
  } catch {
    /* non-JSON body */
  }
  const fields = parseFieldErrors(res.status, detail)
  let message = 'Something went wrong. Please try again.'
  if (typeof detail === 'string') message = detail
  else if (Array.isArray(detail)) message = Object.values(fields)[0] ?? message
  return new MkaProfileError(res.status, message, fields)
}

export async function getMkaOptions(): Promise<MkaOptions> {
  const res = await fetch(`${getAPIUrl()}mka/profile/options`)
  if (!res.ok) throw await parseError(res)
  return res.json()
}

export async function getMyMkaProfile(token: string): Promise<MkaProfileStatus> {
  const res = await fetch(
    `${getAPIUrl()}mka/profile/me`,
    RequestBodyWithAuthHeader('GET', null, null, token)
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

export async function putMyMkaProfile(
  values: MkaProfileValues,
  token: string
): Promise<MkaProfileStatus> {
  const res = await fetch(
    `${getAPIUrl()}mka/profile/me`,
    RequestBodyWithAuthHeader('PUT', mkaValuesToBody(values), null, token)
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

/** Server profile -> form values. Incomplete (no profile yet) -> empty form. */
export function profileToValues(p: MkaProfileStatus): MkaProfileValues {
  if (!p.complete) return { ...emptyMkaProfile }
  return {
    majlis: p.majlis ?? '',
    mobile: p.mobile ?? '',
    amc_id: p.amc_id ?? '',
    tanzeem: p.tanzeem ?? '',
  }
}

const adminProfileUrl = (userId: number | string, orgId: number | string) =>
  `${getAPIUrl()}mka/profile/user/${userId}?org_id=${orgId}`

/** Admin endpoints: 403/404 get fixed, human messages; other errors parse as usual. */
async function parseAdminError(res: Response): Promise<MkaProfileError> {
  const err = await parseError(res)
  if (res.status === 403) {
    return new MkaProfileError(403, 'Only organization admins can edit profiles.', err.fields)
  }
  if (res.status === 404) {
    return new MkaProfileError(404, 'This member was not found in the organization.', err.fields)
  }
  return err
}

/** Admin: read a member's profile (org admins / superadmins only). */
export async function getMemberMkaProfile(
  userId: number | string,
  orgId: number | string,
  token: string
): Promise<MkaProfileStatus> {
  const res = await fetch(
    adminProfileUrl(userId, orgId),
    RequestBodyWithAuthHeader('GET', null, null, token)
  )
  if (!res.ok) throw await parseAdminError(res)
  return res.json()
}

/** Admin: FULL REPLACE of a member's profile (always send the complete object). */
export async function putMemberMkaProfile(
  userId: number | string,
  orgId: number | string,
  values: MkaProfileValues,
  token: string
): Promise<MkaProfileStatus> {
  const res = await fetch(
    adminProfileUrl(userId, orgId),
    RequestBodyWithAuthHeader('PUT', mkaValuesToBody(values), null, token)
  )
  if (!res.ok) throw await parseAdminError(res)
  return res.json()
}
