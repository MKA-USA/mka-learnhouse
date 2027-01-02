'use client'
import React, { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, TriangleAlert, X } from 'lucide-react'
import toast from 'react-hot-toast'
import { Button } from '@components/ui/button'
import { Checkbox } from '@components/ui/checkbox'
import { Input } from '@components/ui/input'
import { Label } from '@components/ui/label'
import { RadioGroup, RadioGroupItem } from '@components/ui/radio-group'
import { Textarea } from '@components/ui/textarea'
import { Multi } from '@components/mka/course-audience/Multi'
import { localDay, normalizeOptions, toggleValue } from '@components/mka/course-audience/logic'
import { fetchCourseAudienceOptions } from '@services/mka/courseAudience'
import { CampaignsApiError, campaignKeys, createCampaign, previewCampaign, updateCampaign, useCampaignCourses, type CampaignsAuth } from '@services/mka/campaigns'
import type { Campaign, CampaignAccess, CampaignPeople, CampaignSchedule } from '@services/mka/campaigns.types'
import { CampaignsError, Loading, Notice } from './parts'
import {
  SCHEDULES, dayText, emptyForm, errorText, formFrom, formsEqual, labelOf, payloadFrom, plural, validateForm, type CampaignForm,
} from './logic'

const MAX_DATES = 10

export function useAudienceOptions(auth: CampaignsAuth) {
  const q = useQuery({
    queryKey: ['mka-course-audience-options', auth.orgId],
    queryFn: () => fetchCourseAudienceOptions(auth.orgId, auth.token),
    staleTime: 5 * 60_000,
  })
  return { options: useMemo(() => normalizeOptions(q.data), [q.data]), loading: q.isLoading, failed: q.isError && !q.data, retry: () => void q.refetch() }
}

const Section = ({ title, hint, children }: { title: string; hint?: string; children: React.ReactNode }) => (
  <section aria-label={title} className="space-y-4 rounded-xl bg-white p-4 nice-shadow sm:p-5">
    <div>
      <h2 className="text-base font-bold text-gray-900">{title}</h2>
      {hint ? <p className="text-sm text-gray-500">{hint}</p> : null}
    </div>
    {children}
  </section>
)

const FieldError = ({ id, text }: { id: string; text?: string }) => (text ? <p id={id} role="alert" className="text-sm text-red-700">{text}</p> : null)

export function CampaignEditor({ campaign, access, auth, moved, onSaved, onDirty }: {
  /** null = a new campaign. */
  campaign: Campaign | null
  access: CampaignAccess
  auth: CampaignsAuth
  /** A status change made on this page: edits started on `from` now belong to `to`. */
  moved?: { from: number; to: number } | null
  onSaved: (_saved: Campaign) => void | Promise<void>
  onDirty: (_dirty: boolean) => void
}) {
  // Edits layer over the saved campaign and remember the version they were made on, so a background refresh never
  // wipes them and a save never overwrites someone else's change.
  const [edits, setEdits] = useState<{ form: CampaignForm; version: number } | null>(null)
  const saved = useMemo(() => (campaign ? formFrom(campaign) : emptyForm()), [campaign])
  const form = edits?.form ?? saved
  const started = edits?.version ?? campaign?.version ?? 0
  const version = moved && started === moved.from ? moved.to : started
  const set = (patch: Partial<CampaignForm>) => {
    const next = { ...form, ...patch }
    // Typing back to the saved text is no edit. Compared as typed: trimming here would swallow a space.
    setEdits(JSON.stringify(next) === JSON.stringify(saved) ? null : { form: next, version })
  }
  const dirty = !!edits && !formsEqual(edits.form, saved)
  useEffect(() => onDirty(dirty), [dirty, onDirty])
  useEffect(() => {
    if (!dirty) return
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])

  const coursesQ = useCampaignCourses()
  const { options, loading, failed, retry } = useAudienceOptions(auth)
  const qc = useQueryClient()
  const [tried, setTried] = useState(false)
  const found = validateForm(form)
  const errors = tried ? found : {}

  const saveM = useMutation({
    mutationFn: () => campaign ? updateCampaign(campaign.campaign_uuid, payloadFrom(form), version, auth) : createCampaign(payloadFrom(form), auth),
    onSuccess: async (c) => {
      toast.success('Saved.')
      await onSaved(c) // first, so the form never shows the old text again
      setEdits(null)
      setTried(false)
    },
    // Fetch the latest version now; the edits keep the version they were made on, so a second save is refused too.
    onError: () => { if (campaign) void qc.invalidateQueries({ queryKey: campaignKeys.one(auth.orgId, campaign.campaign_uuid) }) },
  })
  const stale = saveM.error instanceof CampaignsApiError && saveM.error.code === 'stale_version'
  const busy = saveM.isPending

  if (coursesQ.error && !coursesQ.data) return <CampaignsError error={coursesQ.error} onRetry={() => void coursesQ.refetch()} />
  if (!coursesQ.data) return <Loading label="Loading the editor" />

  const listed = new Set(coursesQ.data.map((c) => c.course_id))
  const gone = form.course_ids.filter((id) => !listed.has(id))
  const locked = coursesQ.data.filter((c) => c.signoff_unpublished && form.course_ids.includes(c.course_id))
  const setPeople = (key: keyof CampaignPeople, value: string) => set({ people: { ...form.people, [key]: toggleValue(form.people[key], value) } })
  const setDate = (i: number, value: string) => set({ escalation_dates: form.escalation_dates.map((d, j) => (j === i ? value : d)) })
  // A department head's campaign stays within that department, whoever edits it.
  const department = campaign ? campaign.department : access.is_admin ? null : access.department
  const today = localDay()
  const headEditsSubmitted = !access.is_admin && !!campaign && campaign.status !== 'draft'

  return (
    <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <form
        className="min-w-0 space-y-4"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          setTried(true)
          if (!Object.keys(found).length) saveM.mutate()
        }}
      >
        {headEditsSubmitted ? (
          <Notice tone="amber" role="status">If you save a change, this campaign goes back to draft. No more emails go out until an admin approves it again.</Notice>
        ) : null}

        <Section title="Courses" hint="Required, published courses that have a due date.">
          {coursesQ.data.length === 0 ? (
            <p className="text-sm text-gray-600">No course is ready yet. Open a course&apos;s Audience settings, make it Required and give it a due date.</p>
          ) : (
            <ul aria-describedby="mka-camp-courses-error" className="divide-y divide-gray-100">
              {coursesQ.data.map((c) => (
                <li key={c.course_id} className="flex items-center gap-3 py-2.5">
                  <Checkbox id={`mka-camp-course-${c.course_id}`} checked={form.course_ids.includes(c.course_id)} disabled={busy}
                    onCheckedChange={(on) => set({ course_ids: on === true ? [...form.course_ids, c.course_id] : form.course_ids.filter((id) => id !== c.course_id) })} />
                  {c.image_url ? (
                    <img src={c.image_url} alt="" className="hidden h-10 w-[71px] shrink-0 rounded object-cover sm:block" />
                  ) : null}
                  <Label htmlFor={`mka-camp-course-${c.course_id}`} className="flex min-w-0 flex-1 flex-col items-start gap-0.5 font-normal">
                    <span className="text-gray-900">{c.name}</span>
                    <span className="text-xs text-gray-500">Due {dayText(c.due_on)}</span>
                  </Label>
                </li>
              ))}
            </ul>
          )}
          {gone.length ? (
            <Notice tone="amber">
              <p>{plural(gone.length, 'chosen course is', 'chosen courses are')} no longer published, required or dated, so saving isn&apos;t possible until you remove {gone.length === 1 ? 'it' : 'them'}.</p>
              <Button type="button" variant="outline" size="sm" className="mt-2" onClick={() => set({ course_ids: form.course_ids.filter((id) => listed.has(id)) })}>Remove</Button>
            </Notice>
          ) : null}
          {locked.map((c) => (
            <Notice key={c.course_id} tone="amber">
              <TriangleAlert aria-hidden="true" className="me-1.5 inline size-4" />
              {c.name} needs a sign-off that isn&apos;t published, so nobody can finish it. Publish the sign-off before you launch.
            </Notice>
          ))}
          <FieldError id="mka-camp-courses-error" text={errors.course_ids} />
        </Section>

        <Section title="People" hint={department ? 'Only people in this department the courses are required for get an email.' : 'Only people the courses are required for get an email. Leave these empty to include all of them.'}>
          {failed ? (
            <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-red-700">
              Couldn't load the levels, departments and roles.
              <Button type="button" variant="outline" size="sm" onClick={retry}>Try again</Button>
            </div>
          ) : null}
          <div className="grid gap-4 sm:grid-cols-3">
            <Multi legend="Levels" options={options.levels} value={form.people.levels} disabled={busy} loading={loading} onToggle={(k) => setPeople('levels', k)} />
            {!department ? (
              <Multi legend="Departments" options={options.departments} value={form.people.departments} disabled={busy} loading={loading} onToggle={(k) => setPeople('departments', k)} />
            ) : (
              <div>
                <p className="mb-2 text-sm font-medium text-gray-800">Department</p>
                <p className="text-sm text-gray-700">{labelOf(options.departments, department)}</p>
              </div>
            )}
            <Multi legend="Roles" options={options.roles} value={form.people.roles} disabled={busy} loading={loading} onToggle={(k) => setPeople('roles', k)} />
          </div>
        </Section>

        <Section title="Message" hint="Each person's courses, progress and due dates are added for them.">
          <div className="space-y-1.5">
            <Label htmlFor="mka-camp-name">Campaign name</Label>
            <Input id="mka-camp-name" value={form.name} maxLength={120} disabled={busy} aria-invalid={!!errors.name} aria-describedby="mka-camp-name-help mka-camp-name-error" onChange={(e) => set({ name: e.target.value })} />
            <p id="mka-camp-name-help" className="text-xs text-gray-500">Only shown here and in updates to leaders.</p>
            <FieldError id="mka-camp-name-error" text={errors.name} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="mka-camp-subject">Subject line</Label>
            <Input id="mka-camp-subject" value={form.subject} maxLength={150} disabled={busy} aria-invalid={!!errors.subject} aria-describedby="mka-camp-subject-error" onChange={(e) => set({ subject: e.target.value })} />
            <FieldError id="mka-camp-subject-error" text={errors.subject} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="mka-camp-intro">Opening message (optional)</Label>
            <Textarea id="mka-camp-intro" value={form.intro} maxLength={1000} rows={4} disabled={busy} onChange={(e) => set({ intro: e.target.value })} />
          </div>
        </Section>

        <Section title="Schedule" hint="At most one email a day per person. Emails stop when someone finishes.">
          <RadioGroup value={form.schedule} onValueChange={(v: string) => set({ schedule: v as CampaignSchedule })} disabled={busy} aria-label="Schedule">
            {SCHEDULES.map((s) => (
              <div key={s.value} className="flex items-start gap-2">
                <RadioGroupItem id={`mka-camp-${s.value}`} value={s.value} className="mt-0.5" />
                <Label htmlFor={`mka-camp-${s.value}`} className="flex flex-col items-start gap-0.5 font-normal">
                  <span className="text-gray-900">{s.label}</span>
                  <span className="text-xs text-gray-500">{s.hint}</span>
                </Label>
              </div>
            ))}
          </RadioGroup>
        </Section>

        <Section title="Updates to leaders (optional)" hint="Names who still hasn't finished, on the dates you pick and once after the last due date.">
          <div className="space-y-1.5">
            <Label htmlFor="mka-camp-leaders">Send to</Label>
            <Input id="mka-camp-leaders" value={form.escalation} disabled={busy} placeholder="name@mkausa.org, name@mkausa.org" aria-invalid={!!errors.escalation} aria-describedby="mka-camp-leaders-error" onChange={(e) => set({ escalation: e.target.value })} />
            <FieldError id="mka-camp-leaders-error" text={errors.escalation} />
          </div>
          <fieldset className="space-y-2" disabled={busy}>
            <legend className="text-sm font-medium">Dates</legend>
            {form.escalation_dates.map((d, i) => (
              <div key={i} className="flex items-center gap-2">
                <Input type="date" className="w-auto" value={d} min={today} aria-label={`Date ${i + 1}`} onChange={(e) => setDate(i, e.target.value)} />
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove date ${i + 1}`} onClick={() => set({ escalation_dates: form.escalation_dates.filter((_, j) => j !== i) })}><X aria-hidden="true" /></Button>
                {d && d < today ? <span className="text-xs text-gray-600">Already passed</span> : null}
              </div>
            ))}
            {form.escalation_dates.length < MAX_DATES ? (
              <Button type="button" variant="outline" size="sm" onClick={() => set({ escalation_dates: [...form.escalation_dates, ''] })}><Plus aria-hidden="true" />Add a date</Button>
            ) : null}
          </fieldset>
        </Section>

        {saveM.error ? <Notice tone="red" role="alert">{errorText(saveM.error)}{stale ? ' Your edits are still here; discard them to see the latest version.' : ''}</Notice> : null}
        {tried && Object.keys(found).length ? <p role="alert" className="text-sm text-red-700">Fix the fields marked above, then save.</p> : null}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={busy || (!!campaign && !dirty)}>{busy ? 'Saving...' : campaign ? 'Save changes' : 'Save draft'}</Button>
          {campaign && dirty ? (
            <Button type="button" variant="outline" disabled={busy} onClick={() => { setEdits(null); saveM.reset() }}>Discard changes</Button>
          ) : null}
        </div>
      </form>

      <PreviewPane form={form} campaignUuid={campaign?.campaign_uuid ?? null} auth={auth} blocked={gone.length > 0} />
    </div>
  )
}

function PreviewPane({ form, campaignUuid, auth, blocked }: { form: CampaignForm; campaignUuid: string | null; auth: CampaignsAuth; blocked: boolean }) {
  // Only what changes the preview: the name, schedule and leaders don't, and a half-typed leader address would be refused.
  const key = JSON.stringify({ ...payloadFrom({ ...form, escalation: '', escalation_dates: [], schedule: 'ramp' }), name: '' })
  const [settled, setSettled] = useState(key)
  useEffect(() => {
    const id = setTimeout(() => setSettled(key), 500)
    return () => clearTimeout(id)
  }, [key])
  const ready = form.course_ids.length > 0 && !blocked
  const q = useQuery({
    queryKey: ['mka-campaigns', 'preview', auth.orgId, campaignUuid, settled],
    queryFn: () => previewCampaign(JSON.parse(settled), campaignUuid, auth),
    enabled: ready && JSON.parse(settled).course_ids.length > 0, // not while the first choice is still settling
    placeholderData: (previous) => previous,
    retry: false,
  })
  const stale = q.isFetching || settled !== key
  const p = ready && !q.error ? q.data : undefined
  return (
    <section aria-label="Preview" className="min-w-0 overflow-hidden rounded-xl bg-white nice-shadow xl:sticky xl:top-0">
      <div aria-live="polite" className="space-y-1 border-b border-gray-100 p-4 sm:px-5">
        <h2 className="text-base font-bold text-gray-900">Preview</h2>
        {!ready ? <p className="text-sm text-gray-600">{blocked ? 'Remove the courses that can no longer be used to see the email.' : 'Choose a course to see the email.'}</p>
          : q.error ? <p className="text-sm text-red-700">{errorText(q.error)}</p>
          : !p || stale ? <p className="text-sm text-gray-600">Counting people...</p>
          : (
            <>
              <p className="text-sm font-medium text-gray-900">
                {plural(p.to_email_count, 'person', 'people')} to email
                {p.audience_count > p.to_email_count ? <span className="font-normal text-gray-600">, {p.audience_count - p.to_email_count} already finished</span> : null}
              </p>
              {p.sample_html ? <p className="text-sm text-gray-600">This is what one of them would get. Subject: {p.sample_subject}</p>
                : <p className="text-sm text-gray-600">{p.message ?? 'There is nobody to show an email for.'}</p>}
            </>
          )}
      </div>
      {p?.sample_html ? (
        <iframe title="Email preview" sandbox="" srcDoc={p.sample_html} className={`h-[720px] max-h-[80vh] w-full bg-[#f7f2eb] transition-opacity ${stale ? 'opacity-50' : ''}`} />
      ) : null}
    </section>
  )
}
