'use client'
import React, { useCallback, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Button } from '@components/ui/button'
import { Label } from '@components/ui/label'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@components/ui/tabs'
import { Textarea } from '@components/ui/textarea'
import { localDay } from '@components/mka/course-audience/logic'
import { getUriWithOrg } from '@services/config/config'
import {
  campaignKeys, returnCampaign, sendCampaignNow, sendCampaignTest, stepCampaign, useCampaign, useCampaignAccess, useCampaignsAuth,
  type CampaignsAuth, type VersionStep,
} from '@services/mka/campaigns'
import type { Campaign, CampaignAccess } from '@services/mka/campaigns.types'
import { CampaignEditor, useAudienceOptions } from './CampaignEditor'
import { CampaignResults } from './CampaignResults'
import { LaunchDialog } from './LaunchDialog'
import { CampaignStatusChip, CampaignsError, CampaignsFrame, ConfirmDialog, Loading, Notice, SendingNotice } from './parts'
import { allowedActions, blockingError, errorText, labelOf, nextSendText, peopleText, plural, sendSummary, sendUntilDone, type CampaignAction } from './logic'

type DialogName = 'launch' | 'resume' | 'return' | 'cancel' | 'send_now' | null

export default function CampaignDetail({ orgslug, uuid }: { orgslug: string; uuid: string }) {
  const auth = useCampaignsAuth()
  const access = useCampaignAccess()
  const isNew = uuid === 'new'
  const canView = !!access.data?.can_view
  const q = useCampaign(uuid, canView && !isNew)
  const router = useRouter()
  const qc = useQueryClient()
  const noDirty = useCallback(() => {}, [])

  let body: React.ReactNode
  if (blockingError(access)) body = <CampaignsError error={access.error} onRetry={() => void access.refetch()} />
  else if (access.data && (!canView || (isNew && !access.data.is_admin && !access.data.department))) body = <CampaignsError />
  else if (blockingError(q)) body = <CampaignsError error={q.error} onRetry={() => void q.refetch()} />
  else if (!auth || !access.data || (!isNew && !q.data)) body = <Loading label="Loading campaign" />
  else if (q.data) return <Saved key={uuid} campaign={q.data} access={access.data} auth={auth} />
  else {
    body = (
      <CampaignEditor campaign={null} access={access.data} auth={auth} onDirty={noDirty}
        onSaved={(c) => {
          qc.setQueryData(campaignKeys.one(auth.orgId, c.campaign_uuid), c)
          void qc.invalidateQueries({ queryKey: campaignKeys.list(auth.orgId) })
          router.replace(getUriWithOrg(orgslug, `/dash/campaigns/${encodeURIComponent(c.campaign_uuid)}`))
        }} />
    )
  }
  return <CampaignsFrame crumb={isNew ? 'New campaign' : 'Campaign'} title={isNew ? 'New campaign' : 'Campaign'}>{body}</CampaignsFrame>
}

function Saved({ campaign, access, auth }: { campaign: Campaign; access: CampaignAccess; auth: CampaignsAuth }) {
  const qc = useQueryClient()
  const key = campaignKeys.one(auth.orgId, campaign.campaign_uuid)
  const actions = allowedActions(campaign, access)
  const can = (a: CampaignAction) => actions.includes(a)
  const started = !!campaign.launched_on
  const [tab, setTab] = useState<string>(can('edit') && !started ? 'email' : 'results')
  const [dirty, setDirty] = useState(false)
  /** Our own status change raised the version but not the content, so unsaved edits move with it. */
  const [moved, setMoved] = useState<{ from: number; to: number } | null>(null)
  const [dialog, setDialog] = useState<DialogName>(null)
  const [note, setNote] = useState('')
  const { options } = useAudienceOptions(auth)

  const changed = async (c: Campaign) => {
    await qc.cancelQueries({ queryKey: key }) // an older answer still on its way must not win
    qc.setQueryData(key, c)
    void qc.invalidateQueries({ queryKey: campaignKeys.list(auth.orgId) })
    void qc.invalidateQueries({ queryKey: campaignKeys.results(auth.orgId, campaign.campaign_uuid) })
  }
  const stepped = (c: Campaign) => {
    setMoved({ from: campaign.version, to: campaign.version + 1 }) // not c.version: it may already hold someone else's save
    return changed(c)
  }
  const reload = () => qc.invalidateQueries({ queryKey: key })
  const close = () => setDialog(null)

  const stepM = useMutation({
    mutationFn: (step: VersionStep | 'return') => step === 'return'
      ? returnCampaign(campaign.campaign_uuid, campaign.version, note.trim(), auth)
      : stepCampaign(campaign.campaign_uuid, step, campaign.version, auth),
    onSuccess: (c, step) => {
      toast.success({ submit: 'Sent to an admin for approval.', pause: 'Paused. No emails go out until you resume.', cancel: 'Campaign cancelled.', return: 'Sent back.' }[step])
      void stepped(c)
      close()
      setNote('')
    },
    onError: (e, step) => {
      void reload()
      if (step === 'submit' || step === 'pause') toast.error(errorText(e))
    },
  })
  const testM = useMutation({
    mutationFn: () => sendCampaignTest(campaign.campaign_uuid, auth),
    onSuccess: (r) => toast.success(r.test_mode ? "Test sent to this server's test address." : 'Test sent. Check your inbox.'),
    onError: (e) => toast.error(errorText(e)),
  })
  const sendM = useMutation({
    mutationFn: () => sendUntilDone(() => sendCampaignNow(campaign.campaign_uuid, auth)),
    onSuccess: (r) => {
      close()
      const { ok, text } = sendSummary(r)
      if (ok) toast.success(text)
      else toast.error(text, { duration: 15000 })
    },
    onSettled: () => {
      void reload()
      void qc.invalidateQueries({ queryKey: campaignKeys.results(auth.orgId, campaign.campaign_uuid) })
    },
  })
  const sentBefore = (sendM.error as { sentBefore?: number } | null)?.sentBefore
  const open = (d: DialogName) => { stepM.reset(); sendM.reset(); setDialog(d) }
  const working = stepM.isPending || testM.isPending || sendM.isPending
  // Everything below acts on the saved campaign, so unsaved edits come first.
  const blocked = working || dirty

  return (
    <CampaignsFrame
      crumb={campaign.name}
      title={campaign.name}
      meta={
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 text-sm text-gray-600">
          <CampaignStatusChip status={campaign.status} />
          {campaign.audience_count !== null ? <span>{plural(campaign.to_email_count ?? 0, 'person', 'people')} to email, {campaign.finished_count} finished</span> : null}
          {campaign.status === 'active' ? <span>Next email: {nextSendText(campaign, localDay())}</span> : null}
          {campaign.department ? <span>From {labelOf(options.departments, campaign.department)}</span> : null}
        </div>
      }
      actions={
        <>
          {can('test') ? <Button type="button" variant="outline" onClick={() => testM.mutate()} disabled={blocked}>{testM.isPending ? 'Sending...' : 'Send me a test'}</Button> : null}
          {can('send_now') ? <Button type="button" variant="outline" onClick={() => open('send_now')} disabled={blocked}>Send now</Button> : null}
          {can('return') ? <Button type="button" variant="outline" onClick={() => open('return')} disabled={blocked}>Send back</Button> : null}
          {can('cancel') ? <Button type="button" variant="outline" onClick={() => open('cancel')} disabled={blocked}>Cancel campaign</Button> : null}
          {can('pause') ? <Button type="button" onClick={() => stepM.mutate('pause')} disabled={working}>{stepM.isPending && stepM.variables === 'pause' ? 'Pausing...' : 'Pause'}</Button> : null}
          {can('resume') ? <Button type="button" onClick={() => open('resume')} disabled={blocked}>Resume</Button> : null}
          {can('launch') ? <Button type="button" onClick={() => open('launch')} disabled={blocked}>{campaign.status === 'pending_approval' ? 'Approve and launch' : 'Launch'}</Button> : null}
          {can('submit') ? <Button type="button" onClick={() => stepM.mutate('submit')} disabled={blocked}>{stepM.isPending ? 'Submitting...' : 'Submit for approval'}</Button> : null}
        </>
      }
    >
      <div className="space-y-4">
        {dirty ? <Notice tone="slate" role="status">You have unsaved changes. Save or discard them to test, launch or submit.</Notice> : null}
        {actions.length || campaign.status === 'active' ? <SendingNotice sending={campaign.sending} /> : null}
        {campaign.status === 'draft' && campaign.review_note ? <Notice tone="amber">An admin sent this back: {campaign.review_note}</Notice> : null}
        {campaign.status === 'paused' ? <Notice tone="amber">No emails are going out. {access.is_admin ? 'Check the number of people, then resume.' : 'An admin can resume it.'}</Notice> : null}
        {campaign.unusable_course_ids.length && actions.length ? <Notice tone="amber">{plural(campaign.unusable_course_ids.length, 'course is', 'courses are')} left out of the email because {campaign.unusable_course_ids.length === 1 ? 'it is' : 'they are'} no longer published, required or dated.</Notice> : null}
        {can('edit') ? (
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList>
              <TabsTrigger value="results">Results</TabsTrigger>
              <TabsTrigger value="email">Email and people</TabsTrigger>
            </TabsList>
            <TabsContent value="results" className="pt-2"><CampaignResults campaign={campaign} auth={auth} isAdmin={access.is_admin} /></TabsContent>
            {/* Kept mounted so switching tabs doesn't lose unsaved edits. */}
            <TabsContent value="email" forceMount className="pt-2 data-[state=inactive]:hidden">
              <CampaignEditor campaign={campaign} access={access} auth={auth} moved={moved} onSaved={changed} onDirty={setDirty} />
            </TabsContent>
          </Tabs>
        ) : (
          <>
            <p className="text-sm text-gray-700">
              {campaign.courses.map((c) => c.name).join(', ')}
              <span className="text-gray-500"> · {peopleText(campaign.people, options)}</span>
            </p>
            <CampaignResults campaign={campaign} auth={auth} isAdmin={access.is_admin} />
          </>
        )}
      </div>

      {dialog === 'launch' || dialog === 'resume' ? <LaunchDialog campaign={campaign} step={dialog} auth={auth} onClose={close} onDone={(c) => void stepped(c)} reload={reload} /> : null}
      <ConfirmDialog open={dialog === 'send_now'} onClose={close} title="Send today's emails now?" description="Goes to people who are due a reminder today and haven't had an email from a campaign today, and to leaders if their update is due."
        confirm="Send now" busyLabel="Sending... keep this page open" busy={sendM.isPending} onConfirm={() => sendM.mutate()}
        error={sendM.error ? `${sentBefore ? `${plural(sentBefore, 'email', 'emails')} went out, then it stopped. ` : ''}${errorText(sendM.error)}` : null} />
      <ConfirmDialog open={dialog === 'cancel'} onClose={close} title="Cancel this campaign?" description="Emails stop for good and it can't be restarted. Results stay available."
        confirm="Yes, cancel it" dismiss="Keep campaign" busyLabel="Cancelling..." busy={stepM.isPending} onConfirm={() => stepM.mutate('cancel')} error={stepM.error ? errorText(stepM.error) : null} />
      <ConfirmDialog open={dialog === 'return'} onClose={close} title="Send this back?" description="It returns to draft so the department can change it and submit again."
        confirm="Send back" busyLabel="Sending back..." busy={stepM.isPending} onConfirm={() => stepM.mutate('return')} error={stepM.error ? errorText(stepM.error) : null}>
        <div className="space-y-1.5">
          <Label htmlFor="mka-camp-note">What should change? (optional)</Label>
          <Textarea id="mka-camp-note" value={note} maxLength={1000} rows={3} onChange={(e) => setNote(e.target.value)} />
        </div>
      </ConfirmDialog>
    </CampaignsFrame>
  )
}
