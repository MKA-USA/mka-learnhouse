'use client'

import React, { useEffect, useRef, useState } from 'react'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { MKA_CLAIM_NEUTRAL_COPY, MKA_OFFICE_ACCOUNT_COPY } from '@services/mka/profile'
import { redeemMemberClaimLink } from '@services/mka/memberClaim'

const STORAGE_KEY = 'mka_claim_token'
const LOGIN_NEXT = '/mka/claim'

/**
 * Landing page of a Qaid claim link (/mka/claim?token=...). The token is moved into sessionStorage and removed from
 * the address bar at once, so it never reaches analytics, referrers or the sign-in `next` parameter.
 * Signed out: sign in / sign up, come back to /mka/claim (no token in the URL). Signed in: POST the stored token
 * ONCE, clear it, show the neutral message. The outcome is never shown, except for an office account (own message).
 */
export default function ClaimClient() {
  const session = useLHSession() as any
  const status: string | undefined = session?.status
  const accessToken: string | undefined = session?.data?.tokens?.access_token
  const sentRef = useRef(false)
  const tokenRef = useRef<string | null>(null) // in-memory copy: sessionStorage is only the sign-in round-trip fallback
  const [hasToken, setHasToken] = useState<boolean | null>(null)
  const [storageBlocked, setStorageBlocked] = useState(false)
  const [failed, setFailed] = useState(false)
  const [done, setDone] = useState(false)
  const [office, setOffice] = useState(false)

  // Stash the token from the URL, then strip it from the address bar.
  useEffect(() => {
    const url = new URL(window.location.href)
    const fromUrl = url.searchParams.get('token')
    if (fromUrl) {
      tokenRef.current = fromUrl
      try {
        window.sessionStorage.setItem(STORAGE_KEY, fromUrl)
      } catch {
        setStorageBlocked(true) // the token survives in memory, but not a sign-in redirect
      }
      url.searchParams.delete('token')
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    }
    let stored: string | null = tokenRef.current
    try {
      stored = stored ?? window.sessionStorage.getItem(STORAGE_KEY)
    } catch {
      /* keep the in-memory token */
    }
    setHasToken(!!stored)
  }, [])

  useEffect(() => {
    if (status !== 'unauthenticated' || !hasToken || storageBlocked) return
    window.location.replace(`/login?next=${encodeURIComponent(LOGIN_NEXT)}`)
  }, [status, hasToken, storageBlocked])

  useEffect(() => {
    if (!accessToken || !hasToken || sentRef.current) return
    sentRef.current = true // one POST per page load, even across re-renders
    let token: string | null = tokenRef.current
    tokenRef.current = null
    try {
      token = token ?? window.sessionStorage.getItem(STORAGE_KEY)
      window.sessionStorage.removeItem(STORAGE_KEY)
    } catch {
      /* nothing to clean */
    }
    if (!token) return
    redeemMemberClaimLink(token, accessToken)
      .then((outcome) => {
        setOffice(outcome === 'office_account')
        setDone(true)
      })
      .catch(() => setFailed(true))
  }, [accessToken, hasToken])

  let message = 'One moment...'
  if (storageBlocked && status === 'unauthenticated')
    message = 'Your browser is blocking site storage, so the link cannot survive signing in. Sign in first, then open the link from your Qaid again.'
  else if (hasToken === false) message = 'Please open the link from your Qaid again.'
  else if (failed) message = 'Something went wrong. Please open the link from your Qaid again.'
  else if (done) message = office ? MKA_OFFICE_ACCOUNT_COPY : MKA_CLAIM_NEUTRAL_COPY

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="max-w-md space-y-3 text-center">
        <p role="status" className="text-lg">
          {message}
        </p>
        <p className="text-sm text-neutral-600">
          If you just created your account, verify your email and open this link again.
        </p>
      </div>
    </main>
  )
}
