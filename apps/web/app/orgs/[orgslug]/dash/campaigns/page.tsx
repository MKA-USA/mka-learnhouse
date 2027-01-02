'use client'
// MKA fork: course campaigns (fork-only route; the nav hook lives in DashLeftMenu / DashMobileMenu).
import React, { use } from 'react'
import CampaignsHome from '@components/mka/campaigns/CampaignsHome'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'

export default function CampaignsPage(props: { params: Promise<{ orgslug: string }> }) {
  const { orgslug } = use(props.params)
  return (
    <PrivacyBoundary>
      <CampaignsHome orgslug={orgslug} />
    </PrivacyBoundary>
  )
}
