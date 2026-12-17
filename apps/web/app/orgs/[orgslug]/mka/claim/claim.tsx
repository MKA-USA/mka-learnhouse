'use client'

import React, { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { MKA_CLAIM_NEUTRAL_COPY } from '@services/mka/profile'
import { redeemMemberClaimLink } from '@services/mka/memberClaim'

/**
 * Landing page of a Qaid claim link. Signed out: sign in / sign up through the normal flow and come back with the
 * same ?t=. Signed in: POST the token ONCE and show the neutral message. The outcome is never shown.
 */
export default function ClaimClient() {
  const session = useLHSession() as any
  const token = useSearchParams().get('t') || ''
  const status: string | undefined = session?.status
  const accessToken: string | undefined = session?.data?.tokens?.access_token
  const sentRef = useRef(false)
  const [failed, setFailed] = useState(false)
  const [done, setDone] = useState(false)

  useEffect(() => {
    if (status !== 'unauthenticated' || !token) return
    const back = `${window.location.pathname}${window.location.search}`
    window.location.replace(`/login?next=${encodeURIComponent(back)}`)
  }, [status, token])

  useEffect(() => {
    if (!accessToken || !token || sentRef.current) return
    sentRef.current = true // one POST per page load, whatever happens
    redeemMemberClaimLink(token, accessToken)
      .then(() => setDone(true))
      .catch(() => setFailed(true))
  }, [accessToken, token])

  let message = 'One moment...'
  if (!token) message = 'This link is not valid.'
  else if (failed) message = 'Something went wrong. Please try the link again.'
  else if (done) message = MKA_CLAIM_NEUTRAL_COPY

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <p role="status" className="max-w-md text-center text-lg">
        {message}
      </p>
    </main>
  )
}
