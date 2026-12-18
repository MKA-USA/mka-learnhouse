'use client'
import React from 'react'
import { CircleSlash, ServerCrash, ShieldAlert, Target } from 'lucide-react'
import { Breadcrumbs } from '@components/Objects/Breadcrumbs/Breadcrumbs'
import { StateCard } from '@components/mka/compliance/states'
import { errorStatus } from './hooks'

export const NotAllowedState = () => (
  <StateCard
    icon={<ShieldAlert className="size-5" aria-hidden="true" />}
    title="Not allowed"
    role="status"
  >
    You don&apos;t have access to this page. If you think you should, ask your
    organization admin.
  </StateCard>
)

/** 403 and 404 look the same on purpose: the API never confirms that a program you can't see exists. */
export function GoalsErrorState({
  error,
  onRetry,
}: {
  error: unknown
  onRetry?: () => void
}) {
  const status = errorStatus(error)
  if (status === 403 || status === 404) return <NotAllowedState />
  return (
    <StateCard
      icon={<ServerCrash className="size-5" aria-hidden="true" />}
      title="Couldn't load department goals"
      role="alert"
      action={
        onRetry ? (
          <button
            type="button"
            onClick={onRetry}
            className="rounded-md bg-gray-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-gray-800 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          >
            Try again
          </button>
        ) : undefined
      }
    >
      Something went wrong on our side. Your data is unchanged.
    </StateCard>
  )
}

export const NotFoundState = () => (
  <StateCard
    icon={<CircleSlash className="size-5" aria-hidden="true" />}
    title="Nothing to show here"
    role="status"
  >
    This program doesn&apos;t exist or isn&apos;t visible to you.
  </StateCard>
)

export function PageLoading({
  label = 'Loading department goals',
}: {
  label?: string
}) {
  return (
    <div role="status" aria-label={label} className="animate-pulse space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <div
            key={i}
            className="h-[104px] rounded-xl bg-white p-4 nice-shadow"
          />
        ))}
      </div>
      <div className="h-64 rounded-xl bg-white nice-shadow" />
    </div>
  )
}

/** Page frame shared by all three pages (same chrome as the compliance dashboard). */
export function GoalsFrame({
  crumbs,
  title,
  subtitle,
  meta,
  actions,
  busy,
  children,
}: {
  crumbs: { label: string; href?: string }[]
  title: string
  subtitle?: React.ReactNode
  meta?: React.ReactNode
  actions?: React.ReactNode
  busy?: boolean
  children: React.ReactNode
}) {
  return (
    <div className="flex h-full w-full flex-col bg-[#f8f8f8]">
      <div className="relative z-10 flex-shrink-0 bg-[#fcfbfc] ps-4 pe-4 tracking-tight nice-shadow sm:ps-10 sm:pe-10">
        <div className="pb-4 pt-6">
          <Breadcrumbs
            items={crumbs.map((c, i) => ({
              ...c,
              icon:
                i === 0 ? <Target size={14} aria-hidden="true" /> : undefined,
            }))}
          />
        </div>
        <div className="my-2 py-2 pb-5">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
            <div className="flex min-w-0 flex-col space-y-1">
              <h1 className="pt-3 text-4xl font-bold tracking-tighter">
                {title}
              </h1>
              {subtitle ? (
                <p className="text-md font-medium text-gray-400">{subtitle}</p>
              ) : null}
              {meta}
            </div>
            {actions ? (
              <div className="flex flex-wrap items-center gap-3">{actions}</div>
            ) : null}
          </div>
        </div>
      </div>
      <div className="h-6 flex-shrink-0" />
      <main
        className="flex-1 overflow-y-auto overflow-x-hidden px-4 pb-10 sm:px-10"
        aria-busy={busy}
      >
        {children}
      </main>
    </div>
  )
}

export const linkBtn =
  'inline-flex items-center gap-1.5 rounded-md bg-white px-3 py-1.5 text-sm font-medium text-gray-800 ring-1 ring-inset ring-gray-200 hover:bg-gray-50 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring'
