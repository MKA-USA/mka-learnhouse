'use client'

import React, { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { Button } from '@components/ui/button'
import { checkOwnershipLink, decideOwnershipLink, OwnershipAction } from '@services/mka/memberOwnership'
import { accountLine, OwnershipAccount } from '@components/mka/ownership/accountLine'

const STORAGE_KEY = 'mka_ownership_token'

type Phase = 'loading' | 'ready' | 'invalid' | 'working' | 'confirmed' | 'recorded' | 'rejected' | 'error'

/**
 * Landing page of the ownership email (/mka/ownership?action=confirm|reject&token=...). No sign-in: the emailed token
 * proves the inbox. Like the claim page, the token is moved into sessionStorage and removed from the address bar at
 * once so it never reaches analytics or referrers. Opening the page changes nothing (the check is read-only); the
 * button POSTs, so a mail scanner that opens the link cannot confirm or reject anything.
 */
export default function OwnershipClient() {
  const params = useSearchParams()
  const action: OwnershipAction = params.get('action') === 'reject' ? 'reject' : 'confirm' // not secret: stays in the URL
  const [phase, setPhase] = useState<Phase>('loading')
  const [account, setAccount] = useState<OwnershipAccount | null>(null) // masked email + first initial (never the full email)
  // In-memory copy of the token: sessionStorage is only a reload fallback, so a browser that blocks it still works.
  const tokenRef = useRef<string | null>(null)

  const readToken = (): string | null => {
    if (tokenRef.current) return tokenRef.current
    try {
      return window.sessionStorage.getItem(STORAGE_KEY)
    } catch {
      return null
    }
  }

  useEffect(() => {
    const url = new URL(window.location.href)
    const fromUrl = url.searchParams.get('token')
    if (fromUrl) {
      tokenRef.current = fromUrl
      try {
        window.sessionStorage.setItem(STORAGE_KEY, fromUrl)
      } catch {
        /* storage blocked: the neutral "open the link again" text shows */
      }
      url.searchParams.delete('token')
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    }
    const token = readToken()
    // State is only set from the promise callbacks, never synchronously in the effect body.
    const check = token ? checkOwnershipLink(action, token) : Promise.resolve(null)
    let cancelled = false
    check
      .then((found) => {
        if (cancelled) return
        setAccount(found)
        setPhase(found ? 'ready' : 'invalid')
      })
      .catch(() => {
        if (!cancelled) setPhase('error')
      })
    return () => {
      cancelled = true
    }
  }, [action])

  const submit = () => {
    const token = readToken()
    if (!token) {
      setPhase('invalid')
      return
    }
    setPhase('working')
    decideOwnershipLink(action, token)
      .then((done) => {
        try {
          window.sessionStorage.removeItem(STORAGE_KEY)
        } catch {
          /* nothing to clean */
        }
        setPhase(done ?? 'invalid')
      })
      .catch(() => setPhase('error'))
  }

  const copy: Record<Phase, string> = {
    loading: 'One moment...',
    ready:
      action === 'confirm'
        ? 'An Ilm account was linked to your MKA membership. Is this you?'
        : 'An Ilm account was linked to your MKA membership. Was this not you?',
    invalid: 'This link is no longer valid. If you still need help, contact your Qaid.',
    working: 'One moment...',
    confirmed: 'Thank you. The link is confirmed.',
    recorded: 'Thank you. We recorded your answer. Your Qaid will make the final decision.',
    rejected: 'Thank you. We removed the link and let your Qaid know.',
    error: 'Something went wrong. Please open the link from your email again.',
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="max-w-md space-y-4 text-center">
        <p role="status" className="text-lg">
          {copy[phase]}
        </p>
        {(phase === 'ready' || phase === 'working') && accountLine(account) ? (
          <p className="text-base" data-testid="ownership-account">
            Linked account: <strong>{accountLine(account)}</strong>
          </p>
        ) : null}
        {phase === 'ready' || phase === 'working' ? (
          <Button type="button" onClick={submit} disabled={phase === 'working'}>
            {action === 'confirm' ? 'Yes, this is me' : "This wasn't me"}
          </Button>
        ) : null}
      </div>
    </main>
  )
}
