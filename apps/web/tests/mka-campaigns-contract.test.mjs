// MKA fork: API <-> UI contract for the Campaigns screen. The fixtures in tests/fixtures/mka-campaigns/*.json are REAL
// responses dumped by apps/api/src/tests/routers/test_mka_campaigns_contract_dump.py, checked here against the shapes in
// services/mka/campaigns.types.ts. Keys must match exactly, so a field added or dropped on either side shows up.
import { expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const load = (name) => JSON.parse(readFileSync(join(import.meta.dir, 'fixtures', 'mka-campaigns', `${name}.json`), 'utf8'))

// A shape is a type name ("string", or "string?" when it can be null), [item], {of: value}, a Set of values, or an object.
function problems(shape, v, path = '') {
  if (typeof shape === 'string') {
    if (v === null) return shape.endsWith('?') ? [] : [`${path}: null`]
    return typeof v === shape.replace('?', '') ? [] : [`${path}: ${typeof v}, want ${shape}`]
  }
  if (shape instanceof Set) return shape.has(v) ? [] : [`${path}: unexpected ${JSON.stringify(v)}`]
  if (Array.isArray(shape)) return Array.isArray(v) ? v.flatMap((x, i) => problems(shape[0], x, `${path}[${i}]`)) : [`${path}: not a list`]
  if (v === null || typeof v !== 'object') return [`${path}: not an object`]
  if (shape.of) return Object.entries(v).flatMap(([k, x]) => problems(shape.of, x, `${path}.${k}`))
  const extra = Object.keys(v).filter((k) => !(k in shape)).map((k) => `${path}.${k}: not in the types`)
  return [...extra, ...Object.entries(shape).flatMap(([k, s]) => (k in v ? problems(s, v[k], `${path}.${k}`) : [`${path}.${k}: missing`]))]
}

const ACCESS = { can_view: 'boolean', is_admin: 'boolean', view_all: 'boolean', department: 'string?' }
const CAMPAIGN = {
  campaign_uuid: 'string', name: 'string', subject: 'string', intro: 'string', course_ids: ['number'],
  people: { departments: ['string'], levels: ['string'], roles: ['string'] },
  schedule: new Set(['ramp', 'weekly', 'once']), escalation_emails: ['string'], escalation_dates: ['string'],
  status: new Set(['draft', 'pending_approval', 'active', 'paused', 'finished', 'cancelled']),
  department: 'string?', review_note: 'string?', version: 'number', approved_audience: 'number?', launched_on: 'string?',
  created_at: 'string', updated_at: 'string',
  courses: [{ course_id: 'number', course_uuid: 'string', name: 'string', due_on: 'string' }], unusable_course_ids: ['number'],
  audience_count: 'number?', to_email_count: 'number?', finished_count: 'number?', next_send: 'string?', sending: new Set(['on', 'test', 'off']),
}
const COUNTS = { never_signed_in: 'number', not_started: 'number', in_progress: 'number', finished: 'number' }
const SHAPES = {
  access_admin: ACCESS, access_head: ACCESS, access_viewer: ACCESS, access_none: ACCESS,
  courses: { courses: [{ course_id: 'number', course_uuid: 'string', name: 'string', due_on: 'string', image_url: 'string?', signoff_unpublished: 'boolean' }] },
  preview: { audience_count: 'number', to_email_count: 'number', sample_html: 'string?', sample_subject: 'string?', message: 'string?' },
  detail_draft: CAMPAIGN, detail_pending: CAMPAIGN, detail_ended: CAMPAIGN, list: { campaigns: [CAMPAIGN] },
  send_now: {
    dry_run: 'boolean', would_send: 'number', sent: 'number', failed: 'number', remaining: 'number', escalations: 'number', paused: 'number',
    finished: 'number', errors: 'number', already_handled: 'number', failed_today: 'number', left_out: 'number', unconfirmed: 'number', broken_courses: 'number', test_mode: 'boolean', sending_off: 'string?', stop_reason: 'string?',
  },
  results: {
    total: 'number', counts: COUNTS, history_totals: { of: 'number' }, history_truncated: 'boolean',
    outstanding: [{
      user_id: 'number', email: 'string', role_title: 'string?', department: 'string?', signed_in: 'boolean', group: new Set(Object.keys(COUNTS)),
      courses: [{
        course_id: 'number', title: 'string', due_on: 'string', lessons_done: 'number', lessons_total: 'number',
        status: new Set(['not_started', 'in_progress', 'signoff_needed', 'finished']),
      }],
    }],
    history: [{ kind: new Set(['campaign', 'campaign_escalation']), email: 'string', status: 'string', error: 'string?', test_mode: 'boolean', created_at: 'string', sent_at: 'string?' }],
  },
}

for (const [name, shape] of Object.entries(SHAPES)) {
  test(`${name} matches the types`, () => {
    const { status, body } = load(name)
    expect(status).toBe(200)
    expect(problems(shape, body, name)).toEqual([])
  })
}

test('the lists are not empty, so their items were really checked', () => {
  expect(load('courses').body.courses.length).toBeGreaterThan(0)
  expect(load('list').body.campaigns.length).toBe(2)
  const { outstanding, history } = load('results').body
  expect(outstanding.length && outstanding[0].courses.length && history.length).toBeGreaterThan(0)
})

test('conflicts carry the code the screen reads', () => {
  expect(load('err_409_count_changed').body.detail).toMatchObject({ code: 'count_changed', audience_count: expect.any(Number), to_email_count: expect.any(Number) })
  expect(load('err_409_stale_version').body.detail.code).toBe('stale_version')
})

test('an ended campaign has no live counts', () => {
  expect(load('detail_ended').body).toMatchObject({ status: 'cancelled', audience_count: null, to_email_count: null, finished_count: null })
})
