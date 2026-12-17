'use client'
import React, { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Link2, Loader2 } from 'lucide-react'
import { Button } from '@components/ui/button'
import { Breadcrumbs } from '@components/Objects/Breadcrumbs/Breadcrumbs'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { ErrorState, StateCard } from '@components/mka/compliance/states'
import {
  approveClaim,
  listMembers,
  memberName,
  mintClaimLink,
  rejectClaim,
  type MemberRow,
  type MemberState,
} from '@services/mka/memberQueue'

type Tab = Extract<MemberState, 'unclaimed' | 'pending'>
const TABS: { id: Tab; label: string }[] = [
  { id: 'unclaimed', label: 'Unclaimed' },
  { id: 'pending', label: 'Pending' },
]

/**
 * Qaid member queue: who has not claimed their membership yet (with a one-click claim link) and the claims waiting
 * for an approve / reject decision. Scope is enforced by the API; a 403 renders the no-access state.
 */
export default function MkaMembersPage({ orgslug }: { orgslug: string }) {
  const session = useLHSession() as { data?: { tokens?: { access_token?: string } } } | null
  const token = session?.data?.tokens?.access_token
  const [tab, setTab] = useState<Tab>('unclaimed')
  const queryClient = useQueryClient()
  const key = ['mka-members', orgslug, tab]

  const { data, isPending, error, refetch } = useQuery({
    queryKey: key,
    queryFn: () => listMembers(orgslug, tab, token as string),
    enabled: !!token,
    retry: false,
  })

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6">
      <Breadcrumbs items={[{ label: 'Compliance', href: '/dash/compliance' }, { label: 'Members' }]} />
      <h1 className="mt-3 text-2xl font-bold text-gray-900">Members</h1>
      <p className="mb-4 text-sm text-gray-500">Share claim links with members who have not claimed their membership, and decide waiting claims.</p>

      <div role="tablist" aria-label="Member lists" className="mb-4 flex gap-1 border-b border-gray-200">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            type="button"
            id={`members-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls="members-panel"
            onClick={() => setTab(t.id)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring ${
              tab === t.id ? 'border-gray-900 text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div id="members-panel" role="tabpanel" aria-labelledby={`members-tab-${tab}`}>
        {!token || isPending ? (
          <div className="h-40 animate-pulse rounded-lg bg-gray-100" aria-hidden="true" />
        ) : error ? (
          <ErrorState error={error} onRetry={() => refetch()} />
        ) : data.length === 0 ? (
          <StateCard icon={<Link2 className="size-5" aria-hidden="true" />} title={tab === 'pending' ? 'No claims waiting' : 'Everyone has claimed'} role="status">
            {tab === 'pending' ? 'Claims that need a decision show up here.' : 'No unclaimed members in your area.'}
          </StateCard>
        ) : (
          <ul className="divide-y divide-gray-100 rounded-xl bg-white nice-shadow">
            {data.map((row) => (
              <li key={row.claim?.id ?? `m-${row.id}`} className="flex flex-wrap items-center justify-between gap-3 p-4">
                <MemberCell row={row} />
                {tab === 'unclaimed' ? (
                  <CopyLinkButton row={row} token={token} />
                ) : (
                  <DecideButtons row={row} token={token} onDone={() => queryClient.invalidateQueries({ queryKey: ['mka-members', orgslug] })} />
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}

function MemberCell({ row }: { row: MemberRow }) {
  return (
    <div className="min-w-0">
      <p className="truncate text-sm font-semibold text-gray-900">{memberName(row)}</p>
      <p className="text-sm text-gray-500">
        {row.majlis} · {row.region}
      </p>
      {row.claim ? (
        <p className="mt-1 text-sm text-gray-700">
          Claimed by {row.claim.account_name || 'an account'} ({row.claim.account_email})
        </p>
      ) : null}
    </div>
  )
}

function CopyLinkButton({ row, token }: { row: MemberRow; token: string }) {
  const mint = useMutation({
    mutationFn: async () => {
      const { url } = await mintClaimLink(row.id, token)
      await navigator.clipboard.writeText(url)
    },
    onSuccess: () => toast.success('Claim link copied'),
    onError: () => toast.error("Couldn't create a claim link. Please try again."),
  })
  return (
    <Button type="button" variant="outline" className="bg-white" onClick={() => mint.mutate()} disabled={mint.isPending}>
      {mint.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Link2 aria-hidden="true" />}
      Copy claim link
    </Button>
  )
}

function DecideButtons({ row, token, onDone }: { row: MemberRow; token: string; onDone: () => void }) {
  const claimId = row.claim?.id as number
  const decide = useMutation({
    mutationFn: (verb: 'approve' | 'reject') => (verb === 'approve' ? approveClaim(claimId, token) : rejectClaim(claimId, token)),
    onSuccess: (_r, verb) => toast.success(verb === 'approve' ? 'Claim approved' : 'Claim rejected'),
    onError: () => toast.error("That claim can't be decided any more. The list has been refreshed."),
    onSettled: onDone,
  })
  return (
    <div className="flex gap-2">
      <Button type="button" onClick={() => decide.mutate('approve')} disabled={decide.isPending}>
        Approve
      </Button>
      <Button type="button" variant="outline" className="bg-white" onClick={() => decide.mutate('reject')} disabled={decide.isPending}>
        Reject
      </Button>
    </div>
  )
}
