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

const QUARTER_MONTHS = ['Nov–Jan', 'Feb–Apr', 'May–Jul', 'Aug–Oct'] as const

/** Months a quarter covers. The MKA year starts 1 November. */
export function quarterMonths(q: 1 | 2 | 3 | 4): string {
  return QUARTER_MONTHS[q - 1]
}

/** "Q1 (Nov–Jan)" for a quarter number (1-4). */
export function quarterLabel(q: number): string {
  return q >= 1 && q <= 4
    ? `Q${q} (${quarterMonths(q as 1 | 2 | 3 | 4)})`
    : `Q${q}`
}

/** Chart/series point label for display: "Q1" becomes "Q1 (Nov–Jan)"; "Today" stays. */
export function pointLabel(label: string): string {
  const m = /^Q([1-4])$/.exec(label)
  return m ? quarterLabel(Number(m[1])) : label
}

/** Shared empty-state copy: where a department's member-wide courses are set, and what follows. */
export const MEMBER_COURSES_HELP =
  "Goals start from the department's member-wide courses. An org admin sets them under Compliance, Members, Member-wide courses, and a program appears automatically once a course is added there."

/** Display form of a term: "2026-27" becomes "2026–27". Display only; stored names never change. */
export function fmtTerm(term: string): string {
  return term.replace('-', '–')
}

/** Quarter (1-4) a YYYY-MM-DD date falls in. */
export function quarterOfDate(date: string): 1 | 2 | 3 | 4 {
  const m = Number(date.slice(5, 7))
  if (m === 11 || m === 12 || m === 1) return 1
  if (m >= 2 && m <= 4) return 2
  if (m >= 5 && m <= 7) return 3
  return 4
}

/** "31 Jan 2027": the last day of quarter `q` in `term` ("2026-27"). */
export function quarterEndText(term: string, q: number): string {
  const m = /^(\d{4})-\d{2}$/.exec(term)
  const e = QUARTER_ENDS[q - 1]
  if (!m || !e) return ''
  return `${e.day} ${e.month} ${Number(m[1]) + 1}`
}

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
      label: `Q${q} (${QUARTER_MONTHS[q - 1]}, ends ${day} ${month} ${endYear})`,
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
