import { Metadata } from 'next'
import { Suspense } from 'react'
import PageLoading from '@components/Objects/Loaders/PageLoading'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'
import OwnershipClient from './ownership'

// Fork-only route: the roster-email owner's confirm / reject page (/mka/ownership?action=...&token=...). Never index it.
export const metadata: Metadata = {
  title: 'Confirm your membership',
  robots: { index: false, follow: false },
  referrer: 'no-referrer',
}

export default function MkaOwnershipPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <PrivacyBoundary>
        <OwnershipClient />
      </PrivacyBoundary>
    </Suspense>
  )
}
