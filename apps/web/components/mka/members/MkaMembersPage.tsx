'use client'
import React, { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Link2, Loader2 } from 'lucide-react'
import { Button } from '@components/ui/button'
import { Breadcrumbs } from '@components/Objects/Breadcrumbs/Breadcrumbs'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { ErrorState, StateCard } from '@components/mka/compliance/states'
import MkaMemberReport from '@components/mka/members/MkaMemberReport'
import MkaMemberImportCard from '@components/mka/members/MkaMemberImportCard'
import useAdminStatus from '@components/Hooks/useAdminStatus'
import {
  approveClaim,
  formatDay,
  listMembers,
  MemberQueueError,
  memberName,
  mintClaimLink,
  rejectClaim,
  type MemberRow,
  type MemberState,
} from '@services/mka/memberQueue'

type Tab = Extract<MemberState, 'unclaimed' | 'pending'> | 'report'
const TABS: { id: Tab; label: string }[] = [
  { id: 'unclaimed', label: 'Unclaimed' },
  { id: 'pending', label: 'Pending' },
  { id: 'report', label: 'Report' },
]

/**
 * Qaid member queue: who has not claimed their membership yet (with a one-click claim link) and the claims waiting
 * for an approve / reject decision. Scope is enforced by the API; a 403 renders the no-access state.
 */
export default function MkaMembersPage({ orgslug }: { orgslug: string }) {
  const session = useLHSession() as { data?: { tokens?: { access_token?: string } } } | null
  const token = session?.data?.tokens?.access_token
  const [tab, setTab] = useState<Tab>('unclaimed')
  const [search, setSearch] = useState('')
  const [queueDenied, setQueueDenied] = useState(false)
  const queryClient = useQueryClient()
  // Org admins only (the import endpoint answers 403 to everyone else, so this only decides whether the card shows).
  const { canManageOrg } = useAdminStatus()
  const key = ['mka-members', orgslug, tab]

  const { data, isPending, error, refetch } = useQuery({
    queryKey: key,
    queryFn: () => listMembers(orgslug, tab as 'unclaimed' | 'pending', token as string),
    enabled: !!token && tab !== 'report',
    retry: false,
  })

  // A viewer who may read the reports but not manage members (a national or department head) gets 403 from the queue:
  // land on the Report tab and drop the two queue tabs instead of showing an error. (State adjusted during render,
  // React's documented pattern for deriving state from a changed value.)
  if (!queueDenied && tab !== 'report' && error instanceof MemberQueueError && error.status === 403) {
    setQueueDenied(true)
    setTab('report')
  }

  const needle = search.trim().toLowerCase()
  const rows = (data ?? []).filter(
    (m) => !needle || `${memberName(m)} ${m.amc_id ?? ''} ${m.majlis}`.toLowerCase().includes(needle)
  )
  const tabs = queueDenied ? TABS.filter((t) => t.id === 'report') : TABS

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6">
      <Breadcrumbs items={[{ label: 'Compliance', href: '/dash/compliance' }, { label: 'Members' }]} />
      <h1 className="mt-3 text-2xl font-bold text-gray-900">Members</h1>
      <p className="mb-4 text-sm text-gray-500">Share claim links with members who have not claimed their membership, and decide waiting claims.</p>

      {canManageOrg && token ? <MkaMemberImportCard orgslug={orgslug} token={token} /> : null}

      <div role="tablist" aria-label="Member lists" className="mb-4 flex gap-1 border-b border-gray-200">
        {tabs.map((t) => (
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

      {tab === 'report' ? null : (
        <input
          type="search"
          aria-label="Search by name, AMC ID or majlis"
          placeholder="Search by name, AMC ID or majlis"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="mb-4 w-full rounded-md border border-gray-200 bg-white px-3 py-2 text-sm"
        />
      )}

      <div id="members-panel" role="tabpanel" aria-labelledby={`members-tab-${tab}`}>
        {tab === 'report' ? (
          token ? <MkaMemberReport orgslug={orgslug} token={token} /> : <div className="h-40 animate-pulse rounded-lg bg-gray-100" aria-hidden="true" />
        ) : !token || isPending ? (
          <div className="h-40 animate-pulse rounded-lg bg-gray-100" aria-hidden="true" />
        ) : error ? (
          <ErrorState error={error} onRetry={() => refetch()} />
        ) : rows.length === 0 ? (
          <StateCard icon={<Link2 className="size-5" aria-hidden="true" />} title={needle ? 'No matches' : tab === 'pending' ? 'No claims waiting' : 'Everyone has claimed'} role="status">
            {needle ? 'Try a different name or majlis.' : tab === 'pending' ? 'Claims that need a decision show up here.' : 'No unclaimed members in your area.'}
          </StateCard>
        ) : (
          <ul className="divide-y divide-gray-100 rounded-xl bg-white nice-shadow">
            {rows.map((row) => (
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

/** What a waiting claim means, in the Qaid's words. Only the fields the server sent are rendered. */
function claimNote(claim: NonNullable<MemberRow['claim']>, disputed = false): string {
  if (claim.reason === 'provisional_link') {
    if (disputed) return 'Disputed: another account also claims this member. Decide that claim first.'
    return claim.auto_confirms_at
      ? `Linked, unconfirmed: auto-confirms ${formatDay(claim.auto_confirms_at)}`
      : 'Linked, unconfirmed'
  }
  if (claim.reason === 'contested_provisional') {
    return 'Disputed: another account is linked provisionally to this member. Approving this claim replaces it.'
  }
  return claim.last_name_matches ? 'Last name matches' : 'Last name differs'
}

function MemberCell({ row }: { row: MemberRow }) {
  return (
    <div className="min-w-0">
      <p className="truncate text-sm font-semibold text-gray-900">{memberName(row)}</p>
      <p className="text-sm text-gray-500">
        {row.majlis} · {row.region}
        {row.amc_id ? ` · AMC ${row.amc_id}` : ''}
      </p>
      {row.email !== undefined && (row.state === 'unclaimed' || row.state === 'pending') ? (
        <p className="truncate text-sm text-gray-500">Roster email: {row.email || 'none on file'}</p>
      ) : null}
      {row.claim ? (
        <p className="mt-1 text-sm text-gray-700">
          Claimed by {row.claim.account_name || 'an account'}
          {row.claim.account_email ? ` (${row.claim.account_email})` : ''}
        </p>
      ) : null}
      {row.claim ? <p className="mt-0.5 text-xs text-gray-500">{claimNote(row.claim, row.disputed)}{row.owner_not_notified ? ' Owner not notified: the roster email owner was never emailed, so this link will not auto-confirm.' : ''}</p> : null}
    </div>
  )
}

/**
 * Safari only allows the clipboard write inside the click gesture, so the write starts synchronously with a
 * ClipboardItem whose Blob is a PROMISE (the link is minted while it is pending). If the write is refused the link
 * is shown in a read-only field with its own Copy button (a second, user-initiated click). The URL is never logged
 * or put in a toast.
 */
function CopyLinkButton({ row, token }: { row: MemberRow; token: string }) {
  const [busy, setBusy] = useState(false)
  const [fallbackUrl, setFallbackUrl] = useState<string | null>(null)

  async function copy() {
    setBusy(true)
    setFallbackUrl(null)
    const urlPromise = mintClaimLink(row.id, token).then((r) => r.url)
    try {
      if (!navigator.clipboard || typeof ClipboardItem === 'undefined') throw new Error('no async clipboard')
      await navigator.clipboard.write([
        new ClipboardItem({ 'text/plain': urlPromise.then((url) => new Blob([url], { type: 'text/plain' })) }),
      ])
      toast.success('Claim link copied')
    } catch {
      try {
        setFallbackUrl(await urlPromise)
      } catch {
        toast.error("Couldn't create a claim link. Please try again.")
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex flex-col items-end gap-2">
      <Button type="button" variant="outline" className="bg-white" onClick={copy} disabled={busy}>
        {busy ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Link2 aria-hidden="true" />}
        Copy claim link
      </Button>
      {fallbackUrl ? <FallbackLink url={fallbackUrl} /> : null}
    </div>
  )
}

function FallbackLink({ url }: { url: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-center gap-2">
      <input
        readOnly
        aria-label="Claim link"
        value={url}
        onFocus={(e) => e.currentTarget.select()}
        className="w-64 rounded-md border border-gray-200 bg-gray-50 px-2 py-1 text-xs"
      />
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="bg-white"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(url)
            setCopied(true)
          } catch {
            toast.error('Select the link and copy it manually.')
          }
        }}
      >
        {copied ? 'Copied' : 'Copy'}
      </Button>
    </div>
  )
}

function DecideButtons({ row, token, onDone }: { row: MemberRow; token: string; onDone: () => void }) {
  const claimId = row.claim?.id as number
  const provisional = row.claim?.reason === 'provisional_link'
  const decide = useMutation({
    mutationFn: (verb: 'approve' | 'reject') => (verb === 'approve' ? approveClaim(claimId, token) : rejectClaim(claimId, token)),
    onSuccess: (_r, verb) =>
      toast.success(
        verb === 'approve' ? (provisional ? 'Link confirmed' : 'Claim approved') : provisional ? 'Link removed' : 'Claim rejected'
      ),
    onError: () => toast.error("That claim can't be decided any more. The list has been refreshed."),
    onSettled: onDone,
  })
  return (
    <div className="flex gap-2">
      <Button type="button" onClick={() => decide.mutate('approve')} disabled={decide.isPending}>
        {provisional ? 'Confirm' : 'Approve'}
      </Button>
      <Button type="button" variant="outline" className="bg-white" onClick={() => decide.mutate('reject')} disabled={decide.isPending}>
        Reject
      </Button>
    </div>
  )
}
