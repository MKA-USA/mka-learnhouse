import { describe, expect, test } from 'bun:test'
import {
  coverageText,
  fmtCount,
  fmtPct,
  fmtTerm,
  quarterEndText,
  quarterLabel,
  quarterMonths,
  quarterOfDate,
  quarterOptions,
  sourceLabel,
  statusLabel,
} from '../components/mka/goals/format.ts'

// ── fmtPct ──────────────────────────────────────────────────────────

describe('fmtPct', () => {
  test('null returns dash', () => {
    expect(fmtPct(null)).toBe('—')
  })

  test('undefined returns dash', () => {
    expect(fmtPct(undefined)).toBe('—')
  })

  test('NaN returns dash', () => {
    expect(fmtPct(NaN)).toBe('—')
  })

  test('zero renders 0.0%', () => {
    expect(fmtPct(0)).toBe('0.0%')
  })

  test('100 renders 100.0%', () => {
    expect(fmtPct(100)).toBe('100.0%')
  })

  test('37.5 renders 37.5%', () => {
    expect(fmtPct(37.5)).toBe('37.5%')
  })

  test('negative value', () => {
    expect(fmtPct(-5.123)).toBe('-5.1%')
  })
})

// ── fmtCount ────────────────────────────────────────────────────────

describe('fmtCount', () => {
  test('null returns dash', () => {
    expect(fmtCount(null)).toBe('—')
  })

  test('undefined returns dash', () => {
    expect(fmtCount(undefined)).toBe('—')
  })

  test('zero renders 0', () => {
    expect(fmtCount(0)).toBe('0')
  })

  test('4500 renders 4,500', () => {
    expect(fmtCount(4500)).toBe('4,500')
  })

  test('large number grouping', () => {
    expect(fmtCount(1234567)).toBe('1,234,567')
  })
})

// ── statusLabel ─────────────────────────────────────────────────────

describe('statusLabel', () => {
  test('on_track', () => {
    expect(statusLabel('on_track')).toBe('On track')
  })

  test('behind', () => {
    expect(statusLabel('behind')).toBe('Behind target')
  })

  test('pace_ahead', () => {
    expect(statusLabel('pace_ahead')).toBe('Ahead of pace')
  })

  test('pace_behind', () => {
    expect(statusLabel('pace_behind')).toBe('Behind pace')
  })

  test('no_data returns No data', () => {
    expect(statusLabel('no_data')).toBe('No data')
  })

  test('unknown string returns No data', () => {
    expect(statusLabel('something_else')).toBe('No data')
  })
})

// ── sourceLabel ─────────────────────────────────────────────────────

describe('sourceLabel', () => {
  test('snapshot', () => {
    expect(sourceLabel('snapshot')).toBe('Recorded')
  })

  test('reconstructed', () => {
    expect(sourceLabel('reconstructed')).toBe('Rebuilt from history')
  })

  test('not_recorded', () => {
    expect(sourceLabel('not_recorded')).toBe('Not recorded')
  })

  test('unknown returns Not recorded', () => {
    expect(sourceLabel('anything')).toBe('Not recorded')
  })
})

// ── quarterOptions ──────────────────────────────────────────────────

describe('quarterOptions', () => {
  test('Q1 label for term 2026-27', () => {
    const opts = quarterOptions('2026-27', '2027-06-15')
    expect(opts[0].label).toBe('Q1 (Nov–Jan, ends 31 Jan 2027)')
    expect(opts[0].asOf).toBe('2027-01-31')
  })

  test('Q4 label for term 2026-27', () => {
    const opts = quarterOptions('2026-27', '2027-06-15')
    expect(opts[3].label).toBe('Q4 (Aug–Oct, ends 31 Oct 2027)')
    expect(opts[3].asOf).toBe('2027-10-31')
  })

  test('returns 5 items (Q1-Q4 + Today)', () => {
    const opts = quarterOptions('2026-27', '2027-06-15')
    expect(opts).toHaveLength(5)
    expect(opts[4].label).toBe('Today')
    expect(opts[4].asOf).toBe('2027-06-15')
    expect(opts[4].disabled).toBe(false)
  })

  test('future quarters are disabled', () => {
    const opts = quarterOptions('2026-27', '2026-12-15')
    // Q1 ends 31 Jan 2027 — future, disabled
    expect(opts[0].disabled).toBe(true)
    // Q2 ends 30 Apr 2027 — future, disabled
    expect(opts[1].disabled).toBe(true)
    // Q3 ends 31 Jul 2027 — future, disabled
    expect(opts[2].disabled).toBe(true)
    // Q4 ends 31 Oct 2027 — future, disabled
    expect(opts[3].disabled).toBe(true)
  })

  test('past quarters are not disabled', () => {
    const opts = quarterOptions('2026-27', '2027-08-15')
    // Q1 ended 31 Jan 2027 — past
    expect(opts[0].disabled).toBe(false)
    // Q2 ended 30 Apr 2027 — past
    expect(opts[1].disabled).toBe(false)
    // Q3 ended 31 Jul 2027 — past
    expect(opts[2].disabled).toBe(false)
    // Q4 ends 31 Oct 2027 — future
    expect(opts[3].disabled).toBe(true)
  })

  test('quarter ending today is NOT disabled', () => {
    const opts = quarterOptions('2026-27', '2027-01-31')
    // Q1 ends 31 Jan 2027 — same as today, NOT disabled
    expect(opts[0].disabled).toBe(false)
    // Q2 ends 30 Apr 2027 — future
    expect(opts[1].disabled).toBe(true)
  })

  test('Today item is never disabled', () => {
    const opts = quarterOptions('2026-27', '2026-11-01')
    expect(opts[4].disabled).toBe(false)
  })

  test('malformed term: wrong second year throws', () => {
    expect(() => quarterOptions('2026-28', '2027-01-01')).toThrow(Error)
  })

  test('malformed term: short first year throws', () => {
    expect(() => quarterOptions('26-27', '2027-01-01')).toThrow(Error)
  })

  test('malformed term: trailing character throws', () => {
    expect(() => quarterOptions('2026-27x', '2027-01-01')).toThrow(Error)
  })

  test('term crossing century: 2099-00', () => {
    const opts = quarterOptions('2099-00', '2100-06-01')
    expect(opts[0].label).toBe('Q1 (Nov–Jan, ends 31 Jan 2100)')
    expect(opts[0].asOf).toBe('2100-01-31')
    expect(opts[0].disabled).toBe(false)
  })
})

// ── coverageText ────────────────────────────────────────────────────

describe('coverageText', () => {
  test('normal case', () => {
    expect(coverageText(40, 4500)).toBe('Based on 40 of 4,500 members')
  })

  test('roster zero', () => {
    expect(coverageText(0, 0)).toBe('No members in scope')
  })

  test('scored equals roster', () => {
    expect(coverageText(100, 100)).toBe('Based on 100 of 100 members')
  })

  test('scored zero with non-zero roster', () => {
    expect(coverageText(0, 500)).toBe('Based on 0 of 500 members')
  })
})

// ── quarter months and terms ────────────────────────────────────────

describe('quarterMonths / quarterLabel', () => {
  test('MKA year starts in November', () => {
    expect([1, 2, 3, 4].map((q) => quarterMonths(q))).toEqual([
      'Nov–Jan',
      'Feb–Apr',
      'May–Jul',
      'Aug–Oct',
    ])
  })
  test('label adds the months', () => {
    expect(quarterLabel(2)).toBe('Q2 (Feb–Apr)')
  })
})

describe('fmtTerm', () => {
  test('uses an en dash', () => {
    expect(fmtTerm('2026-27')).toBe('2026–27')
  })
})

describe('quarterOfDate / quarterEndText', () => {
  test('maps dates to quarters', () => {
    expect(quarterOfDate('2026-11-01')).toBe(1)
    expect(quarterOfDate('2027-01-31')).toBe(1)
    expect(quarterOfDate('2027-02-01')).toBe(2)
    expect(quarterOfDate('2027-07-31')).toBe(3)
    expect(quarterOfDate('2027-10-31')).toBe(4)
    expect(quarterOfDate('2026-12-18')).toBe(1)
  })
  test('quarter end text', () => {
    expect(quarterEndText('2026-27', 1)).toBe('31 Jan 2027')
    expect(quarterEndText('2026-27', 4)).toBe('31 Oct 2027')
  })
})
