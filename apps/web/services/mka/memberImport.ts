import { getAPIUrl } from '@services/config/config'

/** Salesforce roster import (`POST /mka/members/import`). Admin only; access control is server-side. */

export type ImportReject = { line: number; contact_id?: string | null; reason: string }

export type ImportReport = {
  dry_run: boolean
  partial: boolean
  import_id: string | number | null
  total_rows: number
  created: number
  updated: number
  unchanged: number
  deactivated: number
  purged: number
  skipped_non_khadim: number
  by_region: Record<string, number>
  by_majlis: Record<string, number>
  rejects: ImportReject[]
  profile_updates: number
  profile_update_failures: number
  automatch: Record<string, number> | null
}

export class MemberImportError extends Error {
  status: number
  /** The API's own message, only for the statuses where it is written for people (403, 413, 422). */
  detail: string | null
  constructor(status: number, detail: string | null) {
    super(`Import failed (${status})`)
    this.name = 'MemberImportError'
    this.status = status
    this.detail = detail
  }
}

export async function importMembers(
  orgSlug: string,
  file: File,
  opts: { apply: boolean; partial: boolean },
  token: string
): Promise<ImportReport> {
  const qs = new URLSearchParams({ org_slug: orgSlug, apply: String(opts.apply), partial: String(opts.partial) })
  const form = new FormData()
  form.append('file', file)
  // No Content-Type header: the browser sets the multipart boundary itself.
  const res = await fetch(`${getAPIUrl()}mka/members/import?${qs}`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    body: form,
    cache: 'no-store',
  })
  if (!res.ok) {
    let detail: string | null = null
    if ([403, 413, 422].includes(res.status)) {
      try {
        const body = (await res.json()) as { detail?: unknown }
        if (typeof body.detail === 'string') detail = body.detail
      } catch {
        // body was not JSON: fall back to the generic message
      }
    }
    throw new MemberImportError(res.status, detail)
  }
  return (await res.json()) as ImportReport
}
