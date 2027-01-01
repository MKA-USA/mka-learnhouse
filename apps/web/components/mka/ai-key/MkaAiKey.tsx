'use client'

import React, { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Button, FieldLabel, INPUT, SectionCard } from '@/design'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import {
  AI_KEY_OFFICE_COPY,
  AI_PROVIDERS,
  getAiKey,
  removeAiKey,
  saveAiKey,
  type AiKeyStatus,
  type AiProvider,
} from '@services/mka/aiKey'

const QUERY_KEY = 'mka-ai-key'
const LOGIN_URL = `/login?next=${encodeURIComponent('/account/ai-key')}`

function SavedKey({ status }: { status: AiKeyStatus }) {
  if (!status.has_key) {
    return <p className="text-sm text-neutral-500">No key saved.</p>
  }
  const label = AI_PROVIDERS.find((p) => p.value === status.provider)?.label
  const checked = status.last_verified_at
    ? new Date(status.last_verified_at).toLocaleDateString()
    : null
  return (
    <div className="space-y-1 text-sm">
      <p className="text-neutral-800">
        {label} key ending in <span className="font-mono">{status.last4}</span>
        {status.model ? `, model ${status.model}` : ''}
        {checked ? `, checked ${checked}` : ''}
      </p>
      {status.last_error && (
        <p role="alert" className="text-rose-600">
          The provider rejected this key the last time it was used. Save a new one.
        </p>
      )}
    </div>
  )
}

export default function MkaAiKey() {
  const session = useLHSession() as any
  const sessionStatus: string | undefined = session?.status
  const token: string | undefined = session?.data?.tokens?.access_token
  const queryClient = useQueryClient()

  const [provider, setProvider] = useState<AiProvider>('anthropic')
  const [key, setKey] = useState('')
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState<'save' | 'remove' | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (sessionStatus === 'unauthenticated') window.location.replace(LOGIN_URL)
  }, [sessionStatus])

  const { data, isError } = useQuery({
    queryKey: [QUERY_KEY, token],
    queryFn: () => getAiKey(token as string),
    enabled: !!token,
    retry: 1,
  })

  // The key lives only in this component's state, never in the query cache.
  async function run(kind: 'save' | 'remove') {
    if (!token) return
    setBusy(kind)
    setError('')
    try {
      const next =
        kind === 'save'
          ? await saveAiKey(token, { provider, key, model })
          : await removeAiKey(token)
      queryClient.setQueryData([QUERY_KEY, token], next)
      setKey('')
      toast.success(kind === 'save' ? 'Key checked and saved' : 'Key removed')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong. Please try again.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <main className="mx-auto w-full max-w-xl space-y-4 px-4 py-10">
      <SectionCard
        title="Your AI key"
        description="AI features you start run on your own provider account, and that provider bills you."
      >
        <div className="space-y-5">
          {data?.is_office_account && (
            <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
              {AI_KEY_OFFICE_COPY}
            </p>
          )}
          {data && !data.enabled && (
            <p className="text-sm text-neutral-500">
              Personal keys are not switched on yet. A saved key is not used.
            </p>
          )}
          {isError ? (
            <p role="alert" className="text-sm text-rose-600">
              Your key settings could not be loaded.
            </p>
          ) : data ? (
            <SavedKey status={data} />
          ) : (
            <p className="text-sm text-neutral-500">Loading...</p>
          )}

          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault()
              run('save')
            }}
          >
            <label className="block">
              <FieldLabel>Provider</FieldLabel>
              <select
                className={INPUT}
                value={provider}
                onChange={(e) => setProvider(e.target.value as AiProvider)}
              >
                {AI_PROVIDERS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <FieldLabel>API key</FieldLabel>
              <input
                type="password"
                className={`${INPUT} ph-no-capture`}
                value={key}
                onChange={(e) => setKey(e.target.value)}
                autoComplete="off"
                spellCheck={false}
                required
              />
            </label>
            <label className="block">
              <FieldLabel hint="Optional">Model</FieldLabel>
              <input
                className={INPUT}
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="Leave empty for the default"
                spellCheck={false}
              />
            </label>
            {error && (
              <p role="alert" className="text-sm text-rose-600">
                {error}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button
                type="submit"
                variant="primary"
                loading={busy === 'save'}
                disabled={!token || !key.trim() || busy !== null}
              >
                Save and check
              </Button>
              {data?.has_key && (
                <Button
                  loading={busy === 'remove'}
                  disabled={busy !== null}
                  onClick={() => run('remove')}
                >
                  Remove key
                </Button>
              )}
            </div>
          </form>
        </div>
      </SectionCard>
    </main>
  )
}
