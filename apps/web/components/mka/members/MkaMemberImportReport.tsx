import React from 'react'
import type { ImportReport } from '@services/mka/memberImport'

const MAX_REJECTS_SHOWN = 50

/** Rejects grouped by reason, biggest group first (ties by reason). */
export function groupRejects(rejects: ImportReport['rejects']): { reason: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const r of rejects) counts.set(r.reason, (counts.get(r.reason) ?? 0) + 1)
  return [...counts].map(([reason, count]) => ({ reason, count })).sort((a, b) => b.count - a.count || a.reason.localeCompare(b.reason))
}

export const sortedCounts = (m: Record<string, number> | null | undefined) =>
  Object.entries(m ?? {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))

const fmt = (n: number) => n.toLocaleString('en-US')

/** What the import report says, in the admin's words. contact_id is deliberately never rendered. */
export default function MkaMemberImportReport({ report }: { report: ImportReport }) {
  const counts: [string, number][] = [
    ['Total rows', report.total_rows],
    ['Created', report.created],
    ['Updated', report.updated],
    ['Unchanged', report.unchanged],
    ['Deactivated', report.deactivated],
    ['Purged', report.purged],
    ['Skipped non-Khadim', report.skipped_non_khadim],
    ['Profile updates', report.profile_updates],
    ['Profile update failures', report.profile_update_failures],
  ]
  const groups = groupRejects(report.rejects)
  const regions = sortedCounts(report.by_region)
  const majlis = sortedCounts(report.by_majlis)
  const automatch = Object.entries(report.automatch ?? {})

  return (
    <div className="mt-4 space-y-4" data-testid="import-report">
      <p className="text-sm font-semibold text-gray-900">{report.dry_run ? 'Dry run — nothing was written' : 'Applied'}</p>

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {counts.map(([label, n]) => (
          <div key={label} className="rounded-lg bg-gray-50 px-3 py-2">
            <dt className="text-xs text-gray-500">{label}</dt>
            <dd className="text-lg font-semibold text-gray-900">{fmt(n)}</dd>
          </div>
        ))}
      </dl>

      {report.rejects.length > 0 ? (
        <section aria-label="Rejected rows">
          <h3 className="text-sm font-semibold text-gray-900">Rejected rows ({fmt(report.rejects.length)})</h3>
          <ul className="mt-1 space-y-0.5 text-sm text-gray-700">
            {groups.map((g) => (
              <li key={g.reason}>
                {g.reason}: {fmt(g.count)}
              </li>
            ))}
          </ul>
          <details className="mt-2">
            <summary className="cursor-pointer text-sm text-gray-600">
              Show first {Math.min(MAX_REJECTS_SHOWN, report.rejects.length)} rejected rows
            </summary>
            <ul className="mt-1 space-y-0.5 text-sm text-gray-700">
              {report.rejects.slice(0, MAX_REJECTS_SHOWN).map((r, i) => (
                <li key={`${r.line}-${i}`}>
                  Line {r.line}: {r.reason}
                </li>
              ))}
            </ul>
          </details>
        </section>
      ) : null}

      {regions.length > 0 ? (
        <section aria-label="By region">
          <h3 className="text-sm font-semibold text-gray-900">By region</h3>
          <table className="mt-1 w-full max-w-md text-sm">
            <thead>
              <tr className="text-start text-xs text-gray-500">
                <th scope="col" className="py-1 font-medium">Region</th>
                <th scope="col" className="py-1 text-end font-medium">Members</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {regions.map(([name, n]) => (
                <tr key={name}>
                  <td className="py-1 text-gray-700">{name}</td>
                  <td className="py-1 text-end text-gray-900">{fmt(n)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}

      {majlis.length > 0 ? (
        <details>
          <summary className="cursor-pointer text-sm font-semibold text-gray-900">By majlis ({fmt(majlis.length)})</summary>
          <ul className="mt-1 space-y-0.5 text-sm text-gray-700">
            {majlis.map(([name, n]) => (
              <li key={name}>
                {name}: {fmt(n)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {automatch.length > 0 ? (
        <section aria-label="Automatch">
          <h3 className="text-sm font-semibold text-gray-900">Automatch</h3>
          <ul className="mt-1 space-y-0.5 text-sm text-gray-700">
            {automatch.map(([k, v]) => (
              <li key={k}>
                {k}: {fmt(v)}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  )
}
