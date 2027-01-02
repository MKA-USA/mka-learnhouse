'use client'
import React, { useRef } from 'react'
import { Ban, CircleCheck, Clock3, Megaphone, PauseCircle, PencilLine, SendHorizontal, ServerCrash, ShieldAlert } from 'lucide-react'
import { Breadcrumbs } from '@components/Objects/Breadcrumbs/Breadcrumbs'
import { StateCard } from '@components/mka/compliance/states'
import { TONE_CLASS } from '@components/mka/compliance/badges'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'
import { Button } from '@components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@components/ui/dialog'
import { CampaignsApiError } from '@services/mka/campaigns'
import type { Campaign, CampaignStatus } from '@services/mka/campaigns.types'
import { cn } from '@/lib/utils'
import { errorText, statusLabel } from './logic'

const STATUS: Record<CampaignStatus, { tone: keyof typeof TONE_CLASS; Icon: typeof Clock3 }> = {
  draft: { tone: 'slate', Icon: PencilLine },
  pending_approval: { tone: 'amber', Icon: Clock3 },
  active: { tone: 'blue', Icon: SendHorizontal },
  paused: { tone: 'amber', Icon: PauseCircle },
  finished: { tone: 'green', Icon: CircleCheck },
  cancelled: { tone: 'slate', Icon: Ban },
}

export function CampaignStatusChip({ status }: { status: CampaignStatus }) {
  const { tone, Icon } = STATUS[status]
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset', TONE_CLASS[tone].chip)}>
      <Icon aria-hidden="true" className="size-3.5 shrink-0" />
      {statusLabel(status)}
    </span>
  )
}

/** Same page chrome as Compliance and Department goals. */
export function CampaignsFrame({ crumb, title, subtitle, meta, actions, busy, children }: {
  crumb?: string
  title: string
  subtitle?: string
  meta?: React.ReactNode
  actions?: React.ReactNode
  busy?: boolean
  children: React.ReactNode
}) {
  return (
    <div className="flex h-full w-full flex-col bg-[#f8f8f8]">
      <div className="relative z-10 flex-shrink-0 bg-[#fcfbfc] px-4 tracking-tight nice-shadow sm:px-10">
        <div className="pb-4 pt-6">
          <Breadcrumbs
            items={[
              { label: 'Campaigns', href: '/dash/campaigns', icon: <Megaphone size={14} aria-hidden="true" /> },
              ...(crumb ? [{ label: crumb }] : []),
            ]}
          />
        </div>
        <div className="flex flex-col gap-4 pb-7 pt-2 sm:flex-row sm:items-end sm:justify-between">
          <div className="min-w-0 space-y-1">
            <h1 className="break-words pt-3 text-3xl font-bold tracking-tighter sm:text-4xl">{title}</h1>
            {subtitle ? <p className="text-md font-medium text-gray-500">{subtitle}</p> : null}
            {meta}
          </div>
          {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
        </div>
      </div>
      <main className="flex-1 overflow-y-auto overflow-x-hidden px-4 pb-10 pt-6 sm:px-10" aria-busy={busy}>
        {children}
      </main>
    </div>
  )
}

export const Loading = ({ label }: { label: string }) => (
  <div role="status" aria-label={label} className="animate-pulse space-y-4">
    <div className="h-28 rounded-xl bg-white nice-shadow" />
    <div className="h-28 rounded-xl bg-white nice-shadow" />
    <div className="h-28 rounded-xl bg-white nice-shadow" />
  </div>
)

/** 403 and 404 read the same: the API never confirms a campaign the viewer can't see. */
export function CampaignsError({ error, onRetry }: { error?: unknown; onRetry?: () => void }) {
  const status = error instanceof CampaignsApiError ? error.status : null
  if (!error || status === 403 || status === 404) {
    return (
      <StateCard icon={<ShieldAlert className="size-5" aria-hidden="true" />} title="Nothing to show here" role="status">
        This page doesn&apos;t exist or you don&apos;t have access to it. If you think you should, ask your organization admin.
      </StateCard>
    )
  }
  return (
    <StateCard
      icon={<ServerCrash className="size-5" aria-hidden="true" />}
      title="Couldn't load campaigns"
      role="alert"
      action={onRetry ? <Button type="button" onClick={onRetry}>Try again</Button> : undefined}
    >
      {errorText(error)}
    </StateCard>
  )
}

export function Notice({ tone, role, children }: { tone: 'amber' | 'red' | 'slate'; role?: 'alert' | 'status'; children: React.ReactNode }) {
  return <div role={role} className={cn('rounded-lg px-4 py-3 text-sm ring-1 ring-inset', TONE_CLASS[tone].chip)}>{children}</div>
}

export function SendingNotice({ sending }: { sending: Campaign['sending'] }) {
  if (sending === 'off') return <Notice tone="amber">Email is switched off on this server. You can prepare and launch campaigns, but nothing goes out until it is switched on.</Notice>
  if (sending === 'test') return <Notice tone="amber">Test mode: every email goes to one test address, not to the people listed here.</Notice>
  return null
}

/** One question, an optional body, and a confirm button. It can't be closed while the action runs. */
export function ConfirmDialog({ open, onClose, title, description, confirm, dismiss = 'Cancel', busyLabel, busy, disabled, error, onConfirm, children }: {
  open: boolean
  onClose: () => void
  title: string
  description: string
  confirm: string
  dismiss?: string
  busyLabel: string
  busy: boolean
  disabled?: boolean
  error?: string | null
  onConfirm: () => void
  children?: React.ReactNode
}) {
  // These dialogs have no Radix trigger, so focus has to be handed back to the button that opened them.
  const opener = useRef<HTMLElement | null>(null)
  return (
    <Dialog open={open} onOpenChange={(next) => !next && !busy && onClose()}>
      <DialogContent
        onOpenAutoFocus={() => { opener.current = document.activeElement as HTMLElement | null }}
        onCloseAutoFocus={(e) => { e.preventDefault(); opener.current?.focus() }}
        className={`${PORTAL_PRIVACY_CLASSES} max-h-[90vh] overflow-y-auto bg-white sm:max-w-md`}
      >
        <DialogHeader className="p-6 pb-2 pe-14">
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <div className="space-y-4 p-6 pt-2">
          {children}
          {error ? <Notice tone="red" role="alert">{error}</Notice> : null}
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{dismiss}</Button>
            <Button type="button" onClick={onConfirm} disabled={busy || disabled}>{busy ? busyLabel : confirm}</Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
