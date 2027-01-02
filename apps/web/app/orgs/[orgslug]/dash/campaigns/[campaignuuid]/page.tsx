'use client'
// MKA fork: one campaign, or `new` for the empty editor.
import React, { use } from 'react'
import CampaignDetail from '@components/mka/campaigns/CampaignDetail'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'

export default function CampaignPage(props: { params: Promise<{ orgslug: string; campaignuuid: string }> }) {
  const { orgslug, campaignuuid } = use(props.params)
  return (
    <PrivacyBoundary>
      <CampaignDetail orgslug={orgslug} uuid={decodeURIComponent(campaignuuid)} />
    </PrivacyBoundary>
  )
}
