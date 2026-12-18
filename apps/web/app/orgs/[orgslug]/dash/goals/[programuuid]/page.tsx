'use client'
// MKA fork: one program's report.
import React, { use } from 'react'
import ProgramReport from '@components/mka/goals/ProgramReport'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'

export default function GoalsProgramPage(props: {
  params: Promise<{ orgslug: string; programuuid: string }>
}) {
  const { orgslug, programuuid } = use(props.params)
  return (
    <PrivacyBoundary>
      <ProgramReport
        orgslug={orgslug}
        programUuid={decodeURIComponent(programuuid)}
      />
    </PrivacyBoundary>
  )
}
