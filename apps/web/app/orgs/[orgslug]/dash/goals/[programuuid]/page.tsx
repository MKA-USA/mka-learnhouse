'use client'
// MKA fork: one program's report.
import React, { use } from 'react'
import ProgramReport from '@components/mka/goals/ProgramReport'

export default function GoalsProgramPage(props: {
  params: Promise<{ orgslug: string; programuuid: string }>
}) {
  const { orgslug, programuuid } = use(props.params)
  return (
    <ProgramReport
      orgslug={orgslug}
      programUuid={decodeURIComponent(programuuid)}
    />
  )
}
