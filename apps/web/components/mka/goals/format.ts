export function fmtPct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v.toFixed(1)}%`
}

export function fmtCount(v: number | null | undefined): string {
  if (v == null) return '—'
  return v.toLocaleString('en-US')
}

export function statusLabel(state: string): string {
  switch (state) {
    case 'on_track':
      return 'On track'
    case 'behind':
      return 'Behind target'
    case 'pace_ahead':
      return 'Ahead of pace'
    case 'pace_behind':
      return 'Behind pace'
    default:
      return 'No data'
  }
}

export function sourceLabel(s: string): string {
  switch (s) {
    case 'snapshot':
      return 'Recorded'
    case 'reconstructed':
      return 'Rebuilt from history'
    case 'not_recorded':
      return 'Not recorded'
    default:
      return 'Not recorded'
  }
}

const QUARTER_ENDS = [
  { q: 1, month: 'Jan', day: 31 },
  { q: 2, month: 'Apr', day: 30 },
  { q: 3, month: 'Jul', day: 31 },
  { q: 4, month: 'Oct', day: 31 },
] as const

export function quarterOptions(
  term: string,
  today: string
): { label: string; asOf: string; disabled: boolean }[] {
  const m = /^(\d{4})-(\d{2})$/.exec(term)
  if (!m) throw new Error(`Malformed term: ${term}`)
  const yyyy = Number(m[1])
  const yyPart = m[2]
  const expected = String((yyyy + 1) % 100).padStart(2, '0')
  if (yyPart !== expected) throw new Error(`Malformed term: ${term}`)

  const endYear = yyyy + 1

  const items: { label: string; asOf: string; disabled: boolean }[] = []
  for (const { q, month, day } of QUARTER_ENDS) {
    const mm = String(
      [
        'Jan',
        'Feb',
        'Mar',
        'Apr',
        'May',
        'Jun',
        'Jul',
        'Aug',
        'Sep',
        'Oct',
        'Nov',
        'Dec',
      ].indexOf(month) + 1
    ).padStart(2, '0')
    const dd = String(day).padStart(2, '0')
    const asOf = `${endYear}-${mm}-${dd}`
    items.push({
      label: `Q${q} (ends ${day} ${month} ${endYear})`,
      asOf,
      disabled: asOf > today,
    })
  }

  items.push({ label: 'Today', asOf: today, disabled: false })
  return items
}

export function coverageText(scored: number, roster: number): string {
  if (roster === 0) return 'No members in scope'
  return `Based on ${fmtCount(scored)} of ${fmtCount(roster)} members`
}
