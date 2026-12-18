'use client'
// MKA fork: program settings (writers only; the API enforces it, the page shows "Not allowed" otherwise).
import React, { use } from 'react'
import ProgramSettings from '@components/mka/goals/ProgramSettings'

export default function GoalsProgramSettingsPage(props: {
  params: Promise<{ orgslug: string; programuuid: string }>
}) {
  const { orgslug, programuuid } = use(props.params)
  return (
    <ProgramSettings
      orgslug={orgslug}
      programUuid={decodeURIComponent(programuuid)}
    />
  )
}
