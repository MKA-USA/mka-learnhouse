'use client'
import React, { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { BarChart3 } from 'lucide-react'
import { Button } from '@components/ui/button'
import { ErrorState, StateCard } from '@components/mka/compliance/states'
import { getAllOrgCourses } from '@services/courses/courses'
import { memberName } from '@services/mka/memberQueue'
import {
  DEPARTMENT_OPTIONS,
  REPORT_STATES,
  getMemberReport,
  listMemberCourses,
  listReportCourses,
  pct,
  setMemberCourses,
  type MemberCourse,
  type ReportBucket,
} from '@services/mka/memberReport'

const stateLabel = (id: string) => REPORT_STATES.find((s) => s.id === id)?.label ?? id

/**
 * Member-wide course report: claim rate and course progress across every active roster member, claimed or not.
 * Scope (rollup only, or rollup plus names inside your majlis/region) is decided by the API. Org admins also get the
 * member-wide course list (which courses count, and for which department).
 */
export default function MkaMemberReport({ orgslug, token }: { orgslug: string; token: string }) {
  const [picked, setPicked] = useState('')
  const courses = useQuery({
    queryKey: ['mka-member-report-courses', orgslug],
    queryFn: () => listReportCourses(orgslug, token),
    retry: false,
  })
  const courseUuid = picked || courses.data?.[0]?.course_uuid || ''

  return (
    <div className="space-y-6">
      {courses.isPending ? (
        <div className="h-40 animate-pulse rounded-lg bg-gray-100" aria-hidden="true" />
      ) : courses.error ? (
        <ErrorState error={courses.error} onRetry={() => courses.refetch()} />
      ) : courses.data.length === 0 ? (
        <StateCard icon={<BarChart3 className="size-5" aria-hidden="true" />} title="No member-wide courses yet" role="status">
          An admin chooses which courses count for the whole membership. They show up here once chosen.
        </StateCard>
      ) : (
        <>
          <label className="block text-sm font-medium text-gray-700">
            Course
            <select
              value={courseUuid}
              onChange={(e) => setPicked(e.target.value)}
              className="mt-1 block w-full max-w-md rounded-md border border-gray-200 bg-white px-3 py-2 text-sm"
            >
              {courses.data.map((c) => (
                <option key={c.course_uuid} value={c.course_uuid}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
          <ReportBody key={courseUuid} orgslug={orgslug} token={token} courseUuid={courseUuid} />
        </>
      )}
      <MemberCourseSettings orgslug={orgslug} token={token} />
    </div>
  )
}

function ReportBody({ orgslug, token, courseUuid }: { orgslug: string; token: string; courseUuid: string }) {
  const { data, isPending, error, refetch } = useQuery({
    queryKey: ['mka-member-report', orgslug, courseUuid],
    queryFn: () => getMemberReport(orgslug, courseUuid, token),
    retry: false,
  })
  const [search, setSearch] = useState('')
  if (isPending) return <div className="h-40 animate-pulse rounded-lg bg-gray-100" aria-hidden="true" />
  if (error) return <ErrorState error={error} onRetry={() => refetch()} />

  const { overall, by_region, by_majlis } = data.rollup
  const needle = search.trim().toLowerCase()
  const rows = (data.rows ?? []).filter((r) => !needle || `${memberName(r)} ${r.majlis}`.toLowerCase().includes(needle))
  return (
    <div className="space-y-6">
      <section aria-label="Overall">
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Stat label="Active members" value={String(overall.total)} />
          <Stat label="Claimed" value={pct(overall.claim_rate)} />
          {REPORT_STATES.map((s) => (
            <Stat key={s.id} label={s.label} value={String(overall[s.id])} />
          ))}
        </dl>
      </section>

      <RollupTable title="By region" first="Region" rows={by_region.map((r) => ({ key: r.region, name: r.region, bucket: r }))} />
      <RollupTable
        title="By majlis"
        first="Majlis"
        rows={by_majlis.map((m) => ({ key: `${m.region}/${m.majlis}`, name: `${m.majlis} (${m.region})`, bucket: m }))}
      />

      {data.rows ? (
        <section aria-label="Members">
          <h2 className="mb-2 text-base font-bold text-gray-900">Members</h2>
          <input
            type="search"
            aria-label="Search by name or majlis"
            placeholder="Search by name or majlis"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="mb-3 w-full rounded-md border border-gray-200 bg-white px-3 py-2 text-sm"
          />
          <ul className="divide-y divide-gray-100 rounded-xl bg-white nice-shadow">
            {rows.map((r) => (
              <li key={r.member_id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                <span className="min-w-0">
                  <span className="font-semibold text-gray-900">{memberName(r)}</span>
                  <span className="ms-2 text-gray-500">{r.majlis}</span>
                </span>
                <span className="text-gray-700">
                  {stateLabel(r.state)}
                  {r.state === 'in_progress' ? ` (${r.lessons_done} of ${r.lessons_total})` : ''}
                </span>
              </li>
            ))}
            {rows.length === 0 ? <li className="p-3 text-sm text-gray-500">No matches.</li> : null}
          </ul>
        </section>
      ) : null}
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-white p-3 nice-shadow">
      <dt className="text-xs text-gray-500">{label}</dt>
      <dd className="text-xl font-bold text-gray-900">{value}</dd>
    </div>
  )
}

function RollupTable({
  title,
  first,
  rows,
}: {
  title: string
  first: string
  rows: { key: string; name: string; bucket: ReportBucket }[]
}) {
  if (rows.length === 0) return null
  return (
    <section aria-label={title}>
      <h2 className="mb-2 text-base font-bold text-gray-900">{title}</h2>
      <div className="overflow-x-auto rounded-xl bg-white nice-shadow">
        <table className="w-full text-start text-sm">
          <thead className="text-xs text-gray-500">
            <tr>
              <th scope="col" className="p-3 font-medium">{first}</th>
              <th scope="col" className="p-3 font-medium">Members</th>
              <th scope="col" className="p-3 font-medium">Claimed</th>
              {REPORT_STATES.map((s) => (
                <th key={s.id} scope="col" className="p-3 font-medium">{s.label}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {rows.map(({ key, name, bucket }) => (
              <tr key={key}>
                <th scope="row" className="p-3 font-medium text-gray-900">{name}</th>
                <td className="p-3">{bucket.total}</td>
                <td className="p-3">{pct(bucket.claim_rate)}</td>
                {REPORT_STATES.map((s) => (
                  <td key={s.id} className="p-3">{bucket[s.id]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

type Draft = { course_uuid: string; department: string }

/** Org admins only: the API answers 403 to everyone else and the section stays hidden. */
function MemberCourseSettings({ orgslug, token }: { orgslug: string; token: string }) {
  const queryClient = useQueryClient()
  const current = useQuery({
    queryKey: ['mka-member-courses', orgslug],
    queryFn: () => listMemberCourses(orgslug, token),
    retry: false,
  })
  const orgCourses = useQuery({
    queryKey: ['mka-org-courses', orgslug],
    queryFn: () => getAllOrgCourses(orgslug, token, true),
    enabled: current.isSuccess,
  })
  const [draft, setDraft] = useState<Draft[] | null>(null)
  const save = useMutation({
    mutationFn: (list: Draft[]) =>
      setMemberCourses(orgslug, list.map((d) => ({ course_uuid: d.course_uuid, department: d.department || null })), token),
    onSuccess: () => {
      toast.success('Member-wide courses saved')
      setDraft(null)
      queryClient.invalidateQueries({ queryKey: ['mka-member-courses', orgslug] })
      queryClient.invalidateQueries({ queryKey: ['mka-member-report-courses', orgslug] })
    },
    onError: () => toast.error("Couldn't save the course list. Please try again."),
  })

  if (!current.isSuccess) return null
  const list: Draft[] = draft ?? current.data.map((c: MemberCourse) => ({ course_uuid: c.course_uuid, department: c.department ?? '' }))
  const chosen = new Set(list.map((d) => d.course_uuid))
  const available = (orgCourses.data ?? []).filter((c: { course_uuid: string }) => !chosen.has(c.course_uuid))
  const nameOf = (uuid: string) => (orgCourses.data ?? []).find((c: { course_uuid: string }) => c.course_uuid === uuid)?.name ?? uuid
  const update = (next: Draft[]) => setDraft(next)

  return (
    <section aria-label="Member-wide courses" className="rounded-xl bg-white p-4 nice-shadow">
      <h2 className="text-base font-bold text-gray-900">Member-wide courses</h2>
      <p className="mb-3 text-sm text-gray-500">
        These courses count for the whole membership. Pick a department to show a course only to that department&apos;s Mohtamim.
      </p>
      <ul className="space-y-2">
        {list.map((d, i) => (
          <li key={d.course_uuid} className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-sm text-gray-900">{nameOf(d.course_uuid)}</span>
            <select
              aria-label={`Department for ${nameOf(d.course_uuid)}`}
              value={d.department}
              onChange={(e) => update(list.map((x, j) => (j === i ? { ...x, department: e.target.value } : x)))}
              className="rounded-md border border-gray-200 bg-white px-2 py-1 text-sm"
            >
              <option value="">All departments</option>
              {DEPARTMENT_OPTIONS.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.name}
                </option>
              ))}
            </select>
            <Button type="button" size="sm" variant="outline" className="bg-white" onClick={() => update(list.filter((_, j) => j !== i))}>
              Remove
            </Button>
          </li>
        ))}
        {list.length === 0 ? <li className="text-sm text-gray-500">No courses chosen.</li> : null}
      </ul>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <select
          aria-label="Add a course"
          value=""
          onChange={(e) => e.target.value && update([...list, { course_uuid: e.target.value, department: '' }])}
          className="rounded-md border border-gray-200 bg-white px-2 py-1 text-sm"
          disabled={orgCourses.isPending}
        >
          <option value="">Add a course…</option>
          {available.map((c: { course_uuid: string; name: string }) => (
            <option key={c.course_uuid} value={c.course_uuid}>
              {c.name}
            </option>
          ))}
        </select>
        <Button type="button" onClick={() => save.mutate(list)} disabled={draft === null || save.isPending}>
          Save
        </Button>
      </div>
    </section>
  )
}
