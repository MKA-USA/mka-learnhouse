'use client'
// MKA fork: member roster queue (fork-only route; Qaid approvals + unclaimed list).
import React, { use } from 'react'
import MkaMembersPage from '@components/mka/members/MkaMembersPage'

export default function MembersPage(props: { params: Promise<{ orgslug: string }> }) {
  const { orgslug } = use(props.params)
  return <MkaMembersPage orgslug={orgslug} />
}
