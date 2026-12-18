import React from 'react'

/**
 * MKA fork: keeps member and roster data out of PostHog.
 *
 * `ph-no-capture` stops autocapture of every click/change inside and makes session replay block the whole subtree
 * (posthog-js default blockClass). `ph-mask` also masks the text of anything that replay still touches (the init
 * already sets `maskTextSelector: '*'`; the class is the per-element backstop). `display: contents` keeps the wrapper
 * out of the layout. Wrap the top level of every page that shows roster rows, member reports, claim queues, goals
 * rollups or ownership prompts. No hooks, so server and client pages can both use it.
 */
export const PRIVACY_CLASSES = 'ph-no-capture ph-mask contents'

/**
 * For Radix content that renders into `document.body` (dialogs, selects, popovers), outside the wrapper above, so the
 * wrapper's classes do not reach it. Same opt-out without `contents`: a fixed-position dialog needs its own box.
 */
export const PORTAL_PRIVACY_CLASSES = 'ph-no-capture ph-mask'

export default function PrivacyBoundary({ children }: { children: React.ReactNode }) {
  return <div className={PRIVACY_CLASSES}>{children}</div>
}
