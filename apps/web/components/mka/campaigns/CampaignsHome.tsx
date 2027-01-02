'use client'
import React from 'react'
import Link from 'next/link'
import { Megaphone, Plus } from 'lucide-react'
import { buttonVariants } from '@components/ui/button'
import { StateCard } from '@components/mka/compliance/states'
import { localDay } from '@components/mka/course-audience/logic'
import { getUriWithOrg } from '@services/config/config'
import { useCampaignAccess, useCampaigns } from '@services/mka/campaigns'
import type { Campaign } from '@services/mka/campaigns.types'
import { CampaignStatusChip, CampaignsError, CampaignsFrame, Loading } from './parts'
import { blockingError, groupCampaigns, nextSendText } from './logic'

const Fact = ({ label, value }: { label: string; value: string }) => (
  <div>
    <dt className="text-xs text-gray-500">{label}</dt>
    <dd className="font-medium tabular-nums text-gray-900">{value}</dd>
  </div>
)

function CampaignRow({ c, href, today }: { c: Campaign; href: string; today: string }) {
  const live = c.audience_count !== null
  return (
    <li className="relative rounded-xl bg-white p-4 nice-shadow transition-shadow focus-within:ring-2 focus-within:ring-ring hover:shadow-lg sm:p-5">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="min-w-0 break-words text-base font-bold text-gray-900">
              <Link href={href} className="after:absolute after:inset-0 after:rounded-xl focus-visible:outline-hidden">{c.name}</Link>
            </h3>
            <CampaignStatusChip status={c.status} />
          </div>
          <p className="text-sm text-gray-600">{c.courses.map((x) => x.name).join(', ') || 'No course in this campaign can be used right now'}</p>
          {c.status === 'draft' && c.review_note ? <p className="text-sm text-amber-800">Sent back: {c.review_note}</p> : null}
        </div>
        <dl className="flex shrink-0 gap-6 text-sm">
          {live ? <Fact label="People" value={String(c.audience_count)} /> : null}
          {live ? <Fact label="Finished" value={String(c.finished_count)} /> : null}
          {live ? <Fact label="Next email" value={nextSendText(c, today)} /> : <Fact label="Results" value="View" />}
        </dl>
      </div>
    </li>
  )
}

export default function CampaignsHome({ orgslug }: { orgslug: string }) {
  const access = useCampaignAccess()
  const canView = !!access.data?.can_view
  const list = useCampaigns(canView)
  const canDraft = !!access.data && (access.data.is_admin || !!access.data.department)
  const today = localDay()
  const href = (id: string) => getUriWithOrg(orgslug, `/dash/campaigns/${encodeURIComponent(id)}`)
  const newLink = canDraft ? (
    <Link href={href('new')} className={buttonVariants()}><Plus aria-hidden="true" />New campaign</Link>
  ) : null

  let body: React.ReactNode
  if (blockingError(access)) body = <CampaignsError error={access.error} onRetry={() => void access.refetch()} />
  else if (access.data && !canView) body = <CampaignsError />
  else if (blockingError(list)) body = <CampaignsError error={list.error} onRetry={() => void list.refetch()} />
  else if (!list.data) body = <Loading label="Loading campaigns" />
  else if (!list.data.length) {
    body = (
      <StateCard icon={<Megaphone className="size-5" aria-hidden="true" />} title="No campaigns yet" role="status" action={newLink}>
        A campaign emails people one message with all the required courses they still have to finish, and reminds them until the due date.
      </StateCard>
    )
  } else {
    body = (
      <div className="space-y-8">
        {groupCampaigns(list.data).map((g) => (
          <section key={g.title} aria-label={g.title}>
            <h2 className="mb-3 text-sm font-semibold text-gray-700">{g.title} <span className="font-normal text-gray-500">({g.items.length})</span></h2>
            <ul className="space-y-3">
              {g.items.map((c) => <CampaignRow key={c.campaign_uuid} c={c} href={href(c.campaign_uuid)} today={today} />)}
            </ul>
          </section>
        ))}
      </div>
    )
  }

  return (
    <CampaignsFrame
      title="Campaigns"
      subtitle="Email people the required courses they still have to finish."
      actions={list.data?.length ? newLink : null}
      busy={list.isFetching}
    >
      {body}
    </CampaignsFrame>
  )
}
