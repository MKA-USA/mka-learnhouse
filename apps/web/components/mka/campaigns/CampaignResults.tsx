'use client'
import React, { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Download, Search } from 'lucide-react'
import toast from 'react-hot-toast'
import { Button } from '@components/ui/button'
import { Input } from '@components/ui/input'
import { TONE_CLASS } from '@components/mka/compliance/badges'
import { getCampaignCsv, useCampaignResults, type CampaignsAuth } from '@services/mka/campaigns'
import type { Campaign, CampaignResults as Results, PersonGroup, SendRow } from '@services/mka/campaigns.types'
import { cn } from '@/lib/utils'
import { CampaignsError, Loading } from './parts'
import { useAudienceOptions } from './CampaignEditor'
import { GROUP_LABELS, blockingError, dayText, errorText, filterOutstanding, labelOf, plural, progressText } from './logic'

const GROUPS: { key: PersonGroup; tone: keyof typeof TONE_CLASS }[] = [
  { key: 'never_signed_in', tone: 'amber' },
  { key: 'not_started', tone: 'slate' },
  { key: 'in_progress', tone: 'blue' },
  { key: 'finished', tone: 'green' },
]
const PAGE = 50

/** Totals, and a filter for the list below. Everyone in "Finished" is done, so that tile isn't a filter. */
function Totals({ data, group, setGroup }: { data: Results; group: PersonGroup | ''; setGroup: (_group: PersonGroup | '') => void }) {
  return (
    <section aria-label="Totals" className="space-y-3">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {GROUPS.map(({ key, tone }) => {
          const n = data.counts[key]
          const body = (
            <>
              <span className="flex items-center gap-1.5 text-xs font-medium text-gray-600">
                <span aria-hidden="true" className={cn('size-2 rounded-full', TONE_CLASS[tone].solid)} />{GROUP_LABELS[key]}
              </span>
              <span className="mt-1 block text-2xl font-bold tracking-tight tabular-nums text-gray-900">{n}</span>
              <span className="text-xs text-gray-500">of {data.total}</span>
            </>
          )
          const box = 'rounded-xl bg-white p-4 text-start nice-shadow'
          return key === 'finished' ? <div key={key} className={box}>{body}</div> : (
            <button key={key} type="button" aria-pressed={group === key} onClick={() => setGroup(group === key ? '' : key)}
              className={cn(box, 'transition-shadow hover:shadow-lg focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring', group === key && 'ring-2 ring-gray-900')}>
              {body}
            </button>
          )
        })}
      </div>
      <div className="flex h-2 overflow-hidden rounded-full bg-gray-200" aria-hidden="true">
        {data.total ? GROUPS.map(({ key, tone }) => <span key={key} className={TONE_CLASS[tone].solid} style={{ width: `${(data.counts[key] / data.total) * 100}%` }} />) : null}
      </div>
    </section>
  )
}

const KIND: Record<SendRow['kind'], string> = { campaign: 'Course email', campaign_escalation: 'Update to leader' }
const when = (iso: string) => new Date(/Z|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })

function History({ data }: { data: Results }) {
  const [failedOnly, setFailedOnly] = useState(false)
  const [shown, setShown] = useState(PAGE)
  const failed = data.history_totals.failed ?? 0
  const sent = data.history_totals.sent ?? 0
  const rows = failedOnly ? data.history.filter((r) => r.status === 'failed') : data.history
  return (
    <section aria-label="Emails sent" className="rounded-xl bg-white p-4 nice-shadow sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-bold text-gray-900">Emails sent</h2>
          <p className="text-sm text-gray-600">
            {sent} sent{failed ? <span className="font-medium text-red-700">, {failed} failed</span> : null} since launch, including updates to leaders and any other campaign these people are in.
            {data.history_truncated ? ' The list shows the newest, plus failures.' : null}
          </p>
        </div>
        {failed ? <Button type="button" variant="outline" size="sm" aria-pressed={failedOnly} onClick={() => setFailedOnly(!failedOnly)}>{failedOnly ? 'Show all' : 'Show failed only'}</Button> : null}
      </div>
      {rows.length ? (
        <ul className="mt-3 divide-y divide-gray-100 text-sm">
          {rows.slice(0, shown).map((r, i) => (
            <li key={`${r.created_at}-${r.email}-${i}`} className="flex flex-col gap-0.5 py-2.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
              <span className="min-w-0 break-words text-gray-900">{r.email}<span className="text-gray-500"> · {KIND[r.kind]}{r.test_mode ? ' · test mode' : ''}</span></span>
              <span className={cn('shrink-0 tabular-nums', r.status === 'failed' ? 'font-medium text-red-700' : 'text-gray-600')}>
                {r.status === 'sent' ? 'Sent' : r.status === 'failed' ? `Failed${r.error ? `: ${r.error}` : ''}` : r.status.replace(/_/g, ' ')} · {when(r.sent_at ?? r.created_at)}
              </span>
            </li>
          ))}
        </ul>
      ) : <p className="mt-3 text-sm text-gray-600">Nothing has been sent yet.</p>}
      {rows.length > shown ? <Button type="button" variant="outline" size="sm" className="mt-3" onClick={() => setShown(shown + PAGE)}>Show more</Button> : null}
    </section>
  )
}

export function CampaignResults({ campaign, auth, isAdmin }: { campaign: Campaign; auth: CampaignsAuth; isAdmin: boolean }) {
  const q = useCampaignResults(campaign.campaign_uuid)
  const { options } = useAudienceOptions(auth)
  const [query, setQuery] = useState('')
  const [group, setGroup] = useState<PersonGroup | ''>('')
  const [shown, setShown] = useState(PAGE)
  const csvM = useMutation({
    mutationFn: () => getCampaignCsv(campaign.campaign_uuid, auth),
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'campaign-outstanding.csv'
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    },
    onError: (e) => toast.error(errorText(e)),
  })

  if (blockingError(q)) return <CampaignsError error={q.error} onRetry={() => void q.refetch()} />
  if (!q.data) return <Loading label="Loading results" />
  const people = q.data.outstanding.map((p) => ({ ...p, department: p.department ? labelOf(options.departments, p.department) : null }))
  const rows = filterOutstanding(people, query, group)
  return (
    <div className="space-y-6">
      <Totals data={q.data} group={group} setGroup={(g) => { setGroup(g); setShown(PAGE) }} />
      <section aria-label="Still to finish" className="rounded-xl bg-white p-4 nice-shadow sm:p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-base font-bold text-gray-900">Still to finish</h2>
            <p aria-live="polite" className="text-sm text-gray-600">{plural(rows.length, 'person', 'people')}{group ? `, ${GROUP_LABELS[group].toLowerCase()}` : ''}</p>
          </div>
          <div className="flex gap-2">
            <div className="relative min-w-0 flex-1 sm:w-64">
              <Search aria-hidden="true" className="pointer-events-none absolute start-2.5 top-2.5 size-4 text-gray-400" />
              <Input type="search" aria-label="Search people" placeholder="Search people or courses" className="ps-8" value={query} onChange={(e) => { setQuery(e.target.value); setShown(PAGE) }} />
            </div>
            {isAdmin ? <Button type="button" variant="outline" onClick={() => csvM.mutate()} disabled={csvM.isPending || !people.length}><Download aria-hidden="true" />{csvM.isPending ? 'Exporting...' : 'CSV'}</Button> : null}
          </div>
        </div>
        {rows.length ? (
          <ul className="mt-3 divide-y divide-gray-100">
            {rows.slice(0, shown).map((p) => (
              <li key={p.user_id} className="grid gap-2 py-3 text-sm md:grid-cols-2 md:gap-6">
                <div className="min-w-0">
                  <p className="break-words font-medium text-gray-900">{p.role_title || p.email}</p>
                  <p className="break-words text-gray-500">{[p.role_title ? p.email : null, p.department].filter(Boolean).join(' · ')}</p>
                  <p className="text-gray-600">{GROUP_LABELS[p.group]}</p>
                </div>
                <ul className="space-y-1">
                  {p.courses.map((c) => (
                    <li key={c.course_id} className="flex justify-between gap-4">
                      <span className="min-w-0 break-words text-gray-800">{c.title}<span className="text-gray-500"> · due {dayText(c.due_on)}</span></span>
                      <span className="shrink-0 tabular-nums text-gray-600">{progressText(c)}</span>
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-3 text-sm text-gray-600">{people.length ? 'No one matches your search.' : q.data.total ? 'Everyone has finished.' : 'Nobody is in this campaign right now.'}</p>
        )}
        {rows.length > shown ? <Button type="button" variant="outline" size="sm" className="mt-3" onClick={() => setShown(shown + PAGE)}>Show more</Button> : null}
      </section>
      <History data={q.data} />
    </div>
  )
}
