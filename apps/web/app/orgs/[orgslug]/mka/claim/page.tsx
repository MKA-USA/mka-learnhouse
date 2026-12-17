import { Metadata } from 'next'
import { Suspense } from 'react'
import PageLoading from '@components/Objects/Loaders/PageLoading'
import ClaimClient from './claim'

// Fork-only route: a Qaid sends this link (/mka/claim?token=...) to one member. Never index it.
export const metadata: Metadata = {
  title: 'Confirm your membership',
  robots: { index: false, follow: false },
}

export default function MkaClaimPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <ClaimClient />
    </Suspense>
  )
}
