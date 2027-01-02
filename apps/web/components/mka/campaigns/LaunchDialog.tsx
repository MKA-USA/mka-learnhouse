'use client'
import React, { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { CampaignsApiError, confirmCampaign, type CampaignsAuth } from '@services/mka/campaigns'
import type { Campaign } from '@services/mka/campaigns.types'
import { ConfirmDialog } from './parts'
import { errorText, launchText, plural } from './logic'

/**
 * Launch or resume. The exact number is on screen, and the server refuses if it changed: the new number then shows
 * here and needs a fresh click. A newer version of the campaign can't be confirmed from here, it has to be read first.
 */
export function LaunchDialog({ campaign, step, auth, onClose, onDone, reload }: {
  campaign: Campaign
  step: 'launch' | 'resume'
  auth: CampaignsAuth
  onClose: () => void
  onDone: (_saved: Campaign) => void
  reload: () => Promise<unknown>
}) {
  const [opened] = useState(campaign.version)
  const changed = campaign.version !== opened
  const m = useMutation({
    mutationFn: () => confirmCampaign(campaign.campaign_uuid, step, campaign.version, campaign.audience_count ?? 0, auth),
    onSuccess: (c) => {
      toast.success(step === 'launch' ? 'Campaign launched.' : 'Campaign resumed.')
      onDone(c)
      onClose()
    },
    onError: async (e) => {
      if (e instanceof CampaignsApiError && e.status === 409) await reload()
    },
  })
  const finished = campaign.finished_count ?? 0
  return (
    <ConfirmDialog
      open
      onClose={onClose}
      title={launchText(campaign.to_email_count ?? 0, campaign.courses.length)}
      description={
        step === 'launch'
          ? 'The first emails go out with the next daily run. Each person gets one email a day at most, and stops hearing from us once they finish.'
          : 'Reminders continue with the next daily run.'
      }
      confirm={step === 'launch' ? 'Launch campaign' : 'Resume campaign'}
      busyLabel={step === 'launch' ? 'Launching...' : 'Resuming...'}
      busy={m.isPending}
      disabled={changed || !campaign.to_email_count}
      error={changed ? 'This campaign changed. Close this and check it before you continue.' : m.error ? errorText(m.error) : null}
      onConfirm={() => m.mutate()}
    >
      <ul className="space-y-1 text-sm text-gray-700">
        {campaign.courses.map((c) => <li key={c.course_id}>{c.name}</li>)}
      </ul>
      {finished ? <p className="text-sm text-gray-600">{plural(finished, 'person has', 'people have')} already finished and won&apos;t be emailed.</p> : null}
    </ConfirmDialog>
  )
}
