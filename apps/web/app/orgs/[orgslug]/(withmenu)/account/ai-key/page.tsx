import { Metadata } from 'next'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'
import MkaAiKey from '@components/mka/ai-key/MkaAiKey'

// Fork-only route (/account/ai-key): bring your own AI key.
export const metadata: Metadata = {
  title: 'Your AI key',
  robots: { index: false, follow: false },
}

export default function MkaAiKeyPage() {
  return (
    <PrivacyBoundary>
      <MkaAiKey />
    </PrivacyBoundary>
  )
}
