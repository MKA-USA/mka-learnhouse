'use client'
// MKA fork: Department goals home (fork-only route; the nav hook lives in DashLeftMenu / DashMobileMenu).
import React, { use } from 'react'
import DepartmentHome from '@components/mka/goals/DepartmentHome'
import PrivacyBoundary from '@components/mka/PrivacyBoundary'

export default function GoalsPage(props: {
  params: Promise<{ orgslug: string }>
}) {
  const { orgslug } = use(props.params)
  return (
    <PrivacyBoundary>
      <DepartmentHome orgslug={orgslug} />
    </PrivacyBoundary>
  )
}
