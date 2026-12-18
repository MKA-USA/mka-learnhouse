import './setup/dom.mjs'
import { describe, expect, test } from 'bun:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import {
  buildChartData,
  ceilingWarning,
  ceilingWarningShort,
  columnLabel,
  fmtMetricValue,
  setupChecklist,
  signedUpShare,
  summaryValue,
  targetsContextLine,
  quarterClosed,
  buildRegionTree,
  cellKey,
  cellsToTargets,
  findTarget,
  gapToTarget,
  moveItem,
  sameDepartment,
  sortSummaries,
  targetChipLabel,
  targetLine,
  targetsToCells,
  termChoices,
  termOf,
  todayLocal,
} from '../components/mka/goals/logic.ts'
import { TooltipProvider } from '../components/ui/tooltip.tsx'
import { TargetsGrid } from '../components/mka/goals/TargetsGrid.tsx'
import { ProgramCard } from '../components/mka/goals/ProgramCard.tsx'
import { RegionTable } from '../components/mka/goals/RegionTable.tsx'

const sum = (o) => ({
  roster: 10,
  claimed: 6,
  not_claimed: 4,
  unconfirmed: 0,
  not_started: 0,
  in_progress: 0,
  completed: 0,
  lesson_count: 0,
  m1: {},
  m2: null,
  m3: 0,
  m4: null,
  avg_progress_claimed: null,
  m5: null,
  m5_coverage: { scored: 0, roster: 10 },
  m5p: {},
  ...o,
})

describe('goals logic', () => {
  test('termOf starts the year on 1 November', () => {
    expect(termOf('2026-10-31')).toBe('2025-26')
    expect(termOf('2026-11-01')).toBe('2026-27')
    expect(termOf('2027-02-09')).toBe('2026-27')
    expect(todayLocal(new Date(2026, 11, 5))).toBe('2026-12-05')
  })
  test('termChoices offers the current term and the previous one, newest first', () => {
    expect(termChoices('2026-12-17')).toEqual(['2026-27', '2025-26'])
    expect(termChoices('2026-10-31')).toEqual(['2025-26', '2024-25'])
    expect(termChoices('2099-11-01')).toEqual(['2099-00', '2098-99'])
  })
  test('targetLine shows target, status and signed gap; M3 is a count', () => {
    const t = {
      quarter: 1,
      metric: 'M2',
      milestone_id: null,
      assignment_id: null,
      target: 40,
      actual: 42.5,
      gap: 2.5,
      pace: null,
      state: 'on_track',
    }
    expect(targetLine(t)).toBe('Target 40.0% · On track · gap +2.5')
    expect(
      targetLine({ ...t, metric: 'M3', target: 1200, gap: -3, state: 'behind' })
    ).toBe('Target 1,200 · Behind target · gap −3.0')
    expect(targetLine({ ...t, gap: null, state: 'no_data' })).toBe(
      'Target 40.0% · No data'
    )
  })
  test('findTarget matches M1 by milestone', () => {
    const ts = [
      { metric: 'M1', milestone_id: 7, target: 1 },
      { metric: 'M1', milestone_id: 8, target: 2 },
      { metric: 'M2', milestone_id: null, target: 3 },
    ]
    expect(findTarget(ts, 'M1', 8).target).toBe(2)
    expect(findTarget(ts, 'M2').target).toBe(3)
    expect(findTarget(ts, 'M4')).toBeUndefined()
    expect(
      targetChipLabel({ metric: 'M1', milestone_id: 7, state: 'behind' })
    ).toBe('Reached milestone: Behind target')
  })
  test('region tree attaches majalis by region; sort puts empty values last either way', () => {
    const tree = buildRegionTree(
      [sum({ region: 'East' }), sum({ region: 'West' })],
      [sum({ region: 'East', majlis: 'Boston' })]
    )
    expect(tree.map((n) => n.majalis.length)).toEqual([1, 0])
    const rows = [
      sum({ region: 'A', m2: 10 }),
      sum({ region: 'B', m2: null }),
      sum({ region: 'C', m2: 30 }),
    ]
    expect(
      sortSummaries(rows, 'm2', 'desc', null, null).map((r) => r.region)
    ).toEqual(['C', 'A', 'B'])
    expect(
      sortSummaries(rows, 'm2', 'asc', null, null).map((r) => r.region)
    ).toEqual(['A', 'C', 'B'])
    expect(gapToTarget(42.5, 40)).toBe(2.5)
    expect(gapToTarget(null, 40)).toBeNull()
  })
  test('chart data: national plus at most 8 regions, nulls kept', () => {
    const regions = 'ABCDEFGHIJ'.split('').map((r) => sum({ region: r, m2: 5 }))
    const { rows, regions: names } = buildChartData(
      [
        { label: 'Q1', national: sum({ m2: 9 }), by_region: regions },
        { label: 'Today', national: sum({ m2: null }), by_region: [] },
      ],
      'm2',
      null
    )
    expect(names).toHaveLength(8)
    expect(rows[0].National).toBe(9)
    expect(rows[1].A).toBeNull()
  })
  test('target cells round-trip, blanks are dropped, junk is rejected', () => {
    const cells = targetsToCells([
      {
        quarter: 2,
        metric: 'M1',
        milestone_id: 7,
        assignment_id: null,
        value: 30,
      },
      {
        quarter: 1,
        metric: 'M5p',
        milestone_id: null,
        assignment_id: 4,
        value: 60,
      },
    ])
    expect(cells[cellKey(2, 'M1', 7)]).toBe('30')
    const ok = cellsToTargets({
      ...cells,
      [cellKey(3, 'M2')]: '  ',
      [cellKey(4, 'M4')]: '55.5',
    })
    expect(ok.ok && ok.targets).toEqual([
      { quarter: 2, metric: 'M1', value: 30, milestone_id: 7 },
      { quarter: 1, metric: 'M5p', value: 60, assignment_id: 4 },
      { quarter: 4, metric: 'M4', value: 55.5 },
    ])
    expect(cellsToTargets({ [cellKey(1, 'M2')]: 'abc' }).ok).toBe(false)
    expect(cellsToTargets({ [cellKey(1, 'M2')]: '-1' }).ok).toBe(false)
  })
  test('moveItem and sameDepartment', () => {
    expect(moveItem([1, 2, 3], 2, 0)).toEqual([3, 1, 2])
    expect(sameDepartment('Sehat-e-Jismani', 'sehat_e_jismani')).toBe(true)
  })
})

describe('goals components render', () => {
  const prog = {
    program_uuid: 'p1',
    name: 'Taleem 101',
    term: '2026-27',
    objective: null,
    headline: null,
    first_snapshot_pending: true,
    current_targets: [],
    last_quarter: null,
    last_quarter_targets: [],
    courses: [],
  }
  test('card with no snapshot never shows zeros, no objective is muted text', () => {
    const html = renderToStaticMarkup(
      React.createElement(ProgramCard, { program: prog, orgslug: 'mka' })
    )
    expect(html).toContain('Figures appear after the first nightly update.')
    // Read-only viewers see no objective prompt and no term chip.
    expect(html).not.toContain('Add an objective')
    expect(html).not.toContain('2026–27')
    expect(html).not.toContain('0.0%')
    expect(html).toContain('/dash/goals/p1')
  })
  test('card prompts: writers get setup links, readers a muted note', () => {
    const live = {
      ...prog,
      first_snapshot_pending: false,
      headline: { m2: 20, m4: 35, roster: 5, snapshot_date: '2027-02-09' },
    }
    const writer = renderToStaticMarkup(
      React.createElement(ProgramCard, {
        program: live,
        orgslug: 'mka',
        canWrite: true,
        currentQuarter: 2,
      })
    )
    expect(writer).toContain('Add an objective')
    expect(writer).toContain('/dash/goals/p1/settings#details')
    expect(writer).toContain('Set Q2 targets')
    expect(writer).toContain('/dash/goals/p1/settings#targets')
    const reader = renderToStaticMarkup(
      React.createElement(ProgramCard, {
        program: live,
        orgslug: 'mka',
        canWrite: false,
        currentQuarter: 2,
      })
    )
    expect(reader).toContain('No targets this quarter')
    expect(reader).not.toContain('Set Q2 targets')
    // Before the first nightly update the card can't know about targets: no prompt either way.
    const pending = renderToStaticMarkup(
      React.createElement(ProgramCard, {
        program: prog,
        orgslug: 'mka',
        canWrite: true,
        currentQuarter: 2,
      })
    )
    expect(pending).not.toContain('Set Q2 targets')
    expect(pending).not.toContain('No targets this quarter')
  })
  test('card with a headline and a behind target uses amber, never red', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        TooltipProvider,
        null,
        React.createElement(ProgramCard, {
          orgslug: 'mka',
          program: {
            ...prog,
            objective: 'Finish it',
            first_snapshot_pending: false,
            headline: {
              m2: 20,
              m4: 35,
              roster: 5,
              snapshot_date: '2027-02-09',
            },
            current_targets: [
              {
                quarter: 2,
                metric: 'M2',
                milestone_id: null,
                assignment_id: null,
                target: 40,
                actual: 20,
                gap: -20,
                pace: null,
                state: 'behind',
              },
            ],
          },
        })
      )
    )
    expect(html).toContain('20.0%')
    expect(html).toContain('As of 2027-02-09')
    expect(html).toContain('Completed: Behind target')
    expect(html).toContain('amber')
    expect(html).not.toMatch(/red-|overdue|non-compliant/)
  })
  test('card shows the last closed quarter as "Q<n> result" with its closed verdict', () => {
    const t = (state, metric, actual) => ({
      quarter: 1,
      metric,
      milestone_id: null,
      assignment_id: null,
      target: 30,
      actual,
      gap: actual - 30,
      pace: null,
      state,
    })
    const html = renderToStaticMarkup(
      React.createElement(ProgramCard, {
        orgslug: 'mka',
        program: {
          ...prog,
          last_quarter: 1,
          last_quarter_targets: [
            t('on_track', 'M2', 40),
            t('behind', 'M4', 10),
          ],
        },
      })
    )
    expect(html).toContain('Q1 (Nov–Jan) result')
    expect(html).toContain('Completed: On track')
    expect(html).toContain('Average progress: Behind target')
    expect(html).not.toMatch(/red-|overdue|non-compliant/)
    const none = renderToStaticMarkup(
      React.createElement(ProgramCard, { program: prog, orgslug: 'mka' })
    )
    expect(none).not.toContain('result')
  })
  test('region table: real header scopes, aria-sort, footer national, expanded majalis', () => {
    const html = renderToStaticMarkup(
      React.createElement(RegionTable, {
        regions: [sum({ region: 'East', m2: 10 })],
        majalis: [sum({ region: 'East', majlis: 'Boston', m2: 5 })],
        national: sum({ m2: 7 }),
        milestoneId: null,
        m2Target: 5,
        showScores: false,
        expandAll: true,
      })
    )
    expect(html).toContain('scope="col"')
    expect(html).toContain('aria-sort="ascending"')
    expect(html).toContain('Boston')
    expect(html).toContain('<tfoot')
    expect(html).toContain('Gap to target')
    const collapsed = renderToStaticMarkup(
      React.createElement(RegionTable, {
        regions: [sum({ region: 'East', m2: 10 })],
        majalis: [sum({ region: 'East', majlis: 'Boston' })],
        national: sum({}),
        milestoneId: null,
        m2Target: null,
        showScores: false,
        expandAll: false,
      })
    )
    expect(collapsed).not.toContain('Boston')
    expect(collapsed).not.toContain('Gap to target')
  })
})

describe('targets context', () => {
  test('column headers say what is counted', () => {
    expect(columnLabel('M2')).toBe('Completed the program')
    expect(columnLabel('M3')).toBe('Lessons completed (total)')
    expect(columnLabel('M4')).toBe('Average progress')
    expect(columnLabel('M1', 'Part 1')).toBe('Reached: Part 1')
    expect(columnLabel('M5')).toBe('Average score')
    expect(columnLabel('M5p', 'Quiz')).toBe('Passed: Quiz')
  })
  test('figures format like the report and fall back to an en dash', () => {
    expect(fmtMetricValue('M2', 12.34)).toBe('12.3%')
    expect(fmtMetricValue('M3', 1234)).toBe('1,234')
    expect(fmtMetricValue('M4', null)).toBe('–')
    const s = {
      m1: { 7: 40 },
      m5p: { 3: null },
      m2: 5,
      m3: 9,
      m4: null,
      m5: 70,
    }
    expect(summaryValue(s, 'M1', 7)).toBe(40)
    expect(summaryValue(s, 'M5p', 3)).toBeNull()
    expect(summaryValue(s, 'M3', null)).toBe(9)
    expect(summaryValue(null, 'M2', null)).toBeNull()
  })
  test('context line uses the report numbers', () => {
    expect(signedUpShare(25, 40)).toBe(62.5)
    expect(signedUpShare(0, 0)).toBeNull()
    expect(targetsContextLine(25, 40)).toBe(
      'Percentages count all 40 members in your area, signed up or not. 25 (62.5%) are signed up so far.'
    )
    expect(targetsContextLine(0, 0)).toBeNull()
    expect(targetsContextLine(25, 40, true)).toContain(
      'Average score is the exception: it counts only members with a score.'
    )
  })
  test('a quarter result shows only after its end date has passed (UTC)', () => {
    expect(quarterClosed('2027-01-31', '2027-01-31')).toBe(false)
    expect(quarterClosed('2027-01-31', '2027-02-01')).toBe(true)
  })
  test('ceiling warning only for roster-based metrics above the signed-up share', () => {
    const msg =
      'Above the 62.5% who are signed up today. Reaching it needs more members to sign up.'
    for (const m of ['M1', 'M2', 'M4', 'M5p'])
      expect(ceilingWarning(m, '70', 25, 40)).toBe(msg)
    expect(ceilingWarning('M2', '62.5', 25, 40)).toBeNull()
    expect(ceilingWarning('M2', '', 25, 40)).toBeNull()
    expect(ceilingWarning('M2', '70', 0, 0)).toBeNull()
    // average score divides by scored members, lessons completed is a count
    expect(ceilingWarning('M5', '99', 25, 40)).toBeNull()
    expect(ceilingWarning('M3', '999', 25, 40)).toBeNull()
    expect(ceilingWarningShort(25, 40)).toBe('Above the 62.5% signed up')
  })
})

describe('setup checklist', () => {
  const base = {
    objective: 'Teach it',
    courseCount: 1,
    milestoneCount: 0,
    targets: [],
    term: '2026-27',
    today: '2027-02-10',
  }
  test('names the current quarter and counts only required steps', () => {
    const r = setupChecklist(base)
    expect(r.steps.map((s) => [s.key, s.done])).toEqual([
      ['objective', true],
      ['courses', true],
      ['milestones', false],
      ['targets', false],
    ])
    expect(r.steps[3].label).toBe('Set targets for Q2 (Feb–Apr)')
    expect(r.steps[2].label).toBe('Add milestones (optional)')
    expect([r.requiredDone, r.requiredTotal, r.complete]).toEqual([2, 3, false])
  })
  test('a target in another quarter does not finish the current-quarter step', () => {
    expect(
      setupChecklist({ ...base, targets: [{ quarter: 1 }] }).complete
    ).toBe(false)
    const done = setupChecklist({ ...base, targets: [{ quarter: 2 }] })
    expect(done.complete).toBe(true)
    expect(done.requiredDone).toBe(3)
  })
  test('another term asks for any target', () => {
    const r = setupChecklist({
      ...base,
      term: '2025-26',
      targets: [{ quarter: 4 }],
    })
    expect(r.steps[3].label).toBe('Set targets')
    expect(r.steps[3].done).toBe(true)
  })
  test('blank objective and no courses are not done', () => {
    const r = setupChecklist({ ...base, objective: '  ', courseCount: 0 })
    expect(r.steps.slice(0, 2).map((s) => s.done)).toEqual([false, false])
    expect(setupChecklist({ ...base, objective: null }).steps[0].done).toBe(
      false
    )
  })
})

describe('targets grid context render', () => {
  const sum = (o) => ({
    roster: 40,
    claimed: 25,
    m1: {},
    m5p: {},
    m2: 10,
    m3: 7,
    m4: 20,
    m5: null,
    ...o,
  })
  const props = {
    targets: [
      {
        quarter: 2,
        metric: 'M2',
        milestone_id: null,
        assignment_id: null,
        value: 80,
      },
    ],
    milestones: [],
    assessments: [],
    onSave: async () => {},
  }
  test('shows context, Now, Result and the sign-up warning', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        TooltipProvider,
        null,
        React.createElement(TargetsGrid, {
          ...props,
          figures: {
            national: sum({}),
            points: [
              {
                label: 'Q1',
                as_of: '2026-01-31',
                sources: {},
                national: sum({ m2: 5 }),
                by_region: [],
              },
            ],
            failed: false,
          },
        })
      )
    )
    expect(html).toContain('25 (62.5%) are signed up so far.')
    expect(html).toContain('Now:')
    expect(html).toContain('Result: 5.0%')
    expect(html).toContain('Above the 62.5% who are signed up today.')
    expect(html).toContain('Above the 62.5% signed up')
    expect(html).not.toContain('couldn&#x27;t load')
  })
  test('without figures the grid still renders; failed figures show one muted line', () => {
    const plain = renderToStaticMarkup(React.createElement(TargetsGrid, props))
    expect(plain).toContain('Save targets')
    expect(plain).not.toContain('Now:')
    const failed = renderToStaticMarkup(
      React.createElement(TargetsGrid, {
        ...props,
        figures: { national: null, points: [], failed: true },
      })
    )
    expect(failed).toContain('Current figures couldn&#x27;t load.')
  })
})
