'use client'

import React, { useEffect, useState } from 'react'
import { Button } from '@components/ui/button'
import { checkOwnershipLink, decideOwnershipLink, OwnershipAction } from '@services/mka/memberOwnership'

const STORAGE_KEY = 'mka_ownership_token'

type Phase = 'loading' | 'ready' | 'invalid' | 'working' | 'confirmed' | 'rejected' | 'error'

/**
 * Landing page of the ownership email (/mka/ownership?action=confirm|reject&token=...). No sign-in: the emailed token
 * proves the inbox. Like the claim page, the token is moved into sessionStorage and removed from the address bar at
 * once so it never reaches analytics or referrers. Opening the page changes nothing (GET only checks the link); the
 * button POSTs, so a mail scanner that opens the link cannot confirm or reject anything.
 */
export default function OwnershipClient() {
  const [phase, setPhase] = useState<Phase>('loading')
  const [action, setAction] = useState<OwnershipAction>('confirm')

  useEffect(() => {
    const url = new URL(window.location.href)
    const asked = url.searchParams.get('action') === 'reject' ? 'reject' : 'confirm'
    setAction(asked)
    const fromUrl = url.searchParams.get('token')
    if (fromUrl) {
      try {
        window.sessionStorage.setItem(STORAGE_KEY, fromUrl)
      } catch {
        /* storage blocked: the neutral "open the link again" text shows */
      }
      url.searchParams.delete('token')
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    }
    let token: string | null = null
    try {
      token = window.sessionStorage.getItem(STORAGE_KEY)
    } catch {
      token = null
    }
    if (!token) {
      setPhase('invalid')
      return
    }
    checkOwnershipLink(asked, token)
      .then((ok) => setPhase(ok ? 'ready' : 'invalid'))
      .catch(() => setPhase('error'))
  }, [])

  const submit = () => {
    let token: string | null = null
    try {
      token = window.sessionStorage.getItem(STORAGE_KEY)
    } catch {
      token = null
    }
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
        setPhase(done ? (action === 'confirm' ? 'confirmed' : 'rejected') : 'invalid')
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
    rejected: 'Thank you. We removed the link and let your Qaid know.',
    error: 'Something went wrong. Please open the link from your email again.',
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="max-w-md space-y-4 text-center">
        <p role="status" className="text-lg">
          {copy[phase]}
        </p>
        {phase === 'ready' || phase === 'working' ? (
          <Button type="button" onClick={submit} disabled={phase === 'working'}>
            {action === 'confirm' ? 'Yes, this is me' : "This wasn't me"}
          </Button>
        ) : null}
      </div>
    </main>
  )
}
