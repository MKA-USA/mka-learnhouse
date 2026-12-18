'use client'
import React from 'react'
import Link from 'next/link'
import { getUriWithOrg } from '@services/config/config'

/** Link to where member-wide courses are set. Shown only when the server says the viewer may manage them. */
export function MemberCoursesLink({
  orgslug,
  show,
}: {
  orgslug: string
  show: boolean | undefined
}) {
  if (!show) return null
  return (
    <>
      {' '}
      <Link
        href={getUriWithOrg(orgslug, '/dash/compliance/members')}
        className="rounded-sm font-medium text-gray-800 underline underline-offset-2 hover:text-gray-950 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
      >
        Open member-wide courses
      </Link>
    </>
  )
}
