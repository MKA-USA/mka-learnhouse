'use client'
import React, { useMemo, useState } from 'react'
import Link from 'next/link'
import { Download, Settings, Users } from 'lucide-react'
import { Alert, AlertDescription } from '@components/ui/alert'
import { Button } from '@components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@components/ui/tabs'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@components/ui/tooltip'
import { scopeKind } from '@components/mka/compliance/format'
import { useComplianceScopeQuery } from '@services/mka/compliance'
import { getUriWithOrg } from '@services/config/config'
import { fetchProgramCsv, type GoalGroup } from '@services/mka/goals'
import { AssessmentTable } from './AssessmentTable'
import {
  coverageText,
  fmtCount,
  fmtPct,
  quarterOptions,
  sourceLabel,
  fmtTerm,
} from './format'
import {
  useGoalsToken,
  useProgramDetail,
  useProgramReport,
  useProgramSeries,
} from './hooks'
import {
  distinctSources,
  findTarget,
  GROUP_LABELS,
  hasNotRecorded,
  todayLocal,
} from './logic'
import { MetricTile } from './MetricTile'
import { MilestoneFunnel } from './MilestoneFunnel'
import { RegionTable } from './RegionTable'
import { SeriesChart } from './SeriesChart'
import { GoalsErrorState, GoalsFrame, linkBtn, PageLoading } from './states'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'

const TODAY = 'today'
const CUSTOM = 'custom'

export default function ProgramReport({
  orgslug,
  programUuid,
}: {
  orgslug: string
  programUuid: string
}) {
  const token = useGoalsToken()
  const today = todayLocal()
  const detail = useProgramDetail(orgslug, programUuid)
  const scopeQ = useComplianceScopeQuery(null)
  // A region or majlis viewer's "national" figures are their own scoped total.
  const totalLabel = scopeKind(scopeQ.data) === 'all' ? 'National' : 'Total'
  const [group, setGroup] = useState<GoalGroup>('region')
  const [choice, setChoice] = useState<string>(TODAY)
  const [custom, setCustom] = useState('')
  const [picked, setPicked] = useState<number | null>(null)
  const [csvError, setCsvError] = useState<string | null>(null)

  // "Today" is sent as no date so the server decides what today is; a custom date equal to today is the same.
  const asOf =
    choice === TODAY ? null : choice === CUSTOM ? custom || null : choice
  const regionQ = useProgramReport(
    orgslug,
    programUuid,
    asOf,
    'region',
    !!detail.data && (choice !== CUSTOM || !!custom)
  )
  const majlisQ = useProgramReport(
    orgslug,
    programUuid,
    asOf,
    'majlis',
    !!regionQ.data && group !== 'national'
  )
  const seriesQ = useProgramSeries(
    orgslug,
    programUuid,
    detail.data?.term ?? null,
    !!detail.data
  )

  const options = useMemo(
    () => (detail.data ? quarterOptions(detail.data.term, today) : []),
    [detail.data, today]
  )
  const report = regionQ.data
  const validMilestones = (report?.milestones ?? []).filter((m) => m.valid)
  const milestoneId =
    picked != null && validMilestones.some((m) => m.id === picked)
      ? picked
      : (validMilestones[0]?.id ?? null)
  const national = report?.national
  const hasAssessments = (report?.assessments.length ?? 0) > 0
  const m2Target = report
    ? (findTarget(report.targets, 'M2')?.target ?? null)
    : null
  const canWrite = detail.data?.can_write === true

  const download = async () => {
    if (!token) return
    setCsvError(null)
    try {
      const blob = await fetchProgramCsv(
        orgslug,
        programUuid,
        { asOf, group: group === 'national' ? 'region' : group },
        token
      )
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `department-goals-${asOf ?? today}.csv`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch {
      setCsvError("Couldn't download the CSV. Try again in a moment.")
    }
  }

  let body: React.ReactNode
  if (detail.isPending) body = <PageLoading />
  else if (detail.error && !detail.data)
    body = (
      <GoalsErrorState
        error={detail.error}
        onRetry={() => void detail.refetch()}
      />
    )
  else if (!detail.data) body = null
  else {
    const p = detail.data
    body = (
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-3 rounded-xl bg-white p-3 nice-shadow">
          <Select
            value={choice}
            onValueChange={(v) => {
              setChoice(v)
              setCsvError(null)
            }}
          >
            <SelectTrigger aria-label="As of" className="h-9 w-64 bg-white">
              <SelectValue />
            </SelectTrigger>
            <SelectContent className={PORTAL_PRIVACY_CLASSES}>
              {options.map((o) => (
                <SelectItem
                  key={o.label}
                  value={o.label === 'Today' ? TODAY : o.asOf}
                  disabled={o.disabled}
                >
                  {o.label === 'Today' ? 'Today' : o.label}
                </SelectItem>
              ))}
              <SelectItem value={CUSTOM}>Custom date</SelectItem>
            </SelectContent>
          </Select>
          {choice === CUSTOM ? (
            <input
              type="date"
              aria-label="Custom as-of date"
              max={today}
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
              className="h-9 rounded-md border border-input bg-white px-2 text-sm focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
            />
          ) : null}
          <Tabs
            value={group}
            onValueChange={(v) => setGroup(v as GoalGroup)}
            className="ms-auto"
          >
            <TabsList aria-label="Group by">
              {(['national', 'region', 'majlis'] as GoalGroup[]).map((g) => (
                <TabsTrigger key={g} value={g}>
                  {g === 'national' ? totalLabel : GROUP_LABELS[g]}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>

        {choice === CUSTOM && !custom ? (
          <p className="rounded-xl bg-white p-5 text-sm text-gray-500 nice-shadow">
            Pick a date to see how the program looked then. Dates in the future
            aren&apos;t available.
          </p>
        ) : regionQ.error ? (
          <Alert variant="destructive">
            <AlertDescription className="flex flex-wrap items-center gap-3">
              <span>
                {(regionQ.error as { detail?: string | null }).detail ??
                  "Couldn't load this date. Try again or choose another as-of date."}
              </span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void regionQ.refetch()}
              >
                Try again
              </Button>
            </AlertDescription>
          </Alert>
        ) : !report || !national ? (
          <PageLoading />
        ) : (
          <div
            className={
              'space-y-5 transition-opacity ' +
              (regionQ.isPlaceholderData ? 'opacity-60' : '')
            }
            aria-busy={regionQ.isPlaceholderData}
          >
            <div
              className="flex flex-wrap items-center gap-2"
              aria-label="Where these figures come from"
            >
              {distinctSources(report.sources).map((s) => (
                <Tooltip key={s}>
                  <TooltipTrigger asChild>
                    <span
                      tabIndex={0}
                      className="inline-flex cursor-help items-center rounded-full bg-gray-100 px-2.5 py-0.5 text-xs font-medium text-gray-700 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {sourceLabel(s)}
                    </span>
                  </TooltipTrigger>
                  <TooltipContent className={`${PORTAL_PRIVACY_CLASSES} max-w-xs`}>
                    {report.caveats.length > 0 ? (
                      <ul className="list-disc space-y-1 ps-4">
                        {report.caveats.map((c) => (
                          <li key={c}>{c}</li>
                        ))}
                      </ul>
                    ) : (
                      'No caveats for these figures.'
                    )}
                  </TooltipContent>
                </Tooltip>
              ))}
              {hasNotRecorded(report.sources) ? (
                <span className="text-xs text-gray-500">
                  Scores weren&apos;t recorded for this date.
                </span>
              ) : null}
            </div>

            <section
              aria-label="Headline figures"
              className="grid grid-cols-2 gap-3 lg:grid-cols-5"
            >
              <MetricTile
                label="Reached milestone"
                value={
                  milestoneId == null
                    ? '—'
                    : fmtPct(national.m1[String(milestoneId)] ?? null)
                }
                sub={
                  validMilestones.length === 0
                    ? 'No milestones set'
                    : validMilestones.length === 1
                      ? validMilestones[0].name
                      : undefined
                }
                target={findTarget(report.targets, 'M1', milestoneId)}
              >
                {validMilestones.length >= 2 ? (
                  <Select
                    value={String(milestoneId)}
                    onValueChange={(v) => setPicked(Number(v))}
                  >
                    <SelectTrigger
                      aria-label="Milestone"
                      className="h-8 bg-white text-xs"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent className={PORTAL_PRIVACY_CLASSES}>
                      {validMilestones.map((m) => (
                        <SelectItem key={m.id} value={String(m.id)}>
                          {m.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : null}
              </MetricTile>
              <MetricTile
                label="Completed"
                value={fmtPct(national.m2)}
                sub={`${fmtCount(national.completed)} of ${fmtCount(national.roster)} members`}
                target={findTarget(report.targets, 'M2')}
              />
              <MetricTile
                label="Lessons completed"
                value={fmtCount(national.m3)}
                sub={`Across ${fmtCount(report.lessons_total)} lessons`}
                target={findTarget(report.targets, 'M3')}
              />
              <MetricTile
                label="Average progress"
                value={fmtPct(national.m4)}
                sub={`Among members signed up: ${fmtPct(national.avg_progress_claimed)}`}
                target={findTarget(report.targets, 'M4')}
              />
              {hasAssessments ? (
                <MetricTile
                  label="Average score"
                  value={fmtPct(national.m5)}
                  sub={coverageText(
                    national.m5_coverage.scored,
                    national.m5_coverage.roster
                  )}
                  target={findTarget(report.targets, 'M5')}
                />
              ) : null}
            </section>

            <p className="text-sm text-gray-600">
              {fmtCount(national.roster)} members · {fmtCount(national.claimed)}{' '}
              signed up ·{' '}
              <Tooltip>
                <TooltipTrigger asChild>
                  <span
                    tabIndex={0}
                    className="cursor-help underline decoration-dotted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {fmtCount(national.not_claimed)} not signed up yet
                  </span>
                </TooltipTrigger>
                <TooltipContent className={PORTAL_PRIVACY_CLASSES}>
                  Members on the roster who haven&apos;t created an account yet.
                </TooltipContent>
              </Tooltip>{' '}
              · {fmtCount(national.unconfirmed)} unconfirmed
            </p>

            <SeriesChart
              series={seriesQ.data}
              totalLabel={totalLabel}
              loading={seriesQ.isLoading}
              error={seriesQ.error}
              onRetry={() => void seriesQ.refetch()}
              milestoneId={milestoneId}
              hasMilestones={validMilestones.length > 0}
            />

            {group !== 'national' ? (
              majlisQ.isLoading ? (
                <div
                  className="h-40 animate-pulse rounded-xl bg-white nice-shadow"
                  role="status"
                  aria-label="Loading regions"
                />
              ) : (
                <>
                  {majlisQ.error ? (
                    <Alert variant="destructive" className="mb-3">
                      <AlertDescription className="flex flex-wrap items-center gap-3">
                        <span>Couldn&apos;t load the majalis. Try again.</span>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => void majlisQ.refetch()}
                        >
                          Try again
                        </Button>
                      </AlertDescription>
                    </Alert>
                  ) : null}
                  <RegionTable
                    key={String(group === 'majlis')}
                    totalLabel={totalLabel}
                    regions={report.groups}
                    majalis={majlisQ.data?.groups ?? []}
                    national={national}
                    milestoneId={milestoneId}
                    m2Target={m2Target}
                    showScores={hasAssessments}
                    expandAll={group === 'majlis'}
                  />
                </>
              )
            ) : null}

            <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
              <MilestoneFunnel
                milestones={report.milestones}
                national={national}
              />
              {hasAssessments ? (
                <AssessmentTable
                  assessments={report.assessments}
                  national={national}
                />
              ) : null}
            </div>

            <section
              aria-labelledby="detail-title"
              className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
            >
              <h2
                id="detail-title"
                className="text-base font-bold text-gray-900"
              >
                Member detail
              </h2>
              <p className="mb-3 text-sm text-gray-500">
                See which members have finished a course in its member report.
                {p.courses.length > 0
                  ? ` Courses in this program: ${p.courses.map((c) => c.name).join(', ')}.`
                  : ''}
              </p>
              <Link
                href={getUriWithOrg(orgslug, '/dash/compliance/members')}
                className={linkBtn}
              >
                <Users aria-hidden="true" className="size-4" />
                Open the member report
              </Link>
            </section>
          </div>
        )}
      </div>
    )
  }

  const p = detail.data
  return (
    <TooltipProvider delayDuration={300}>
      <GoalsFrame
        crumbs={[
          { label: 'Department goals', href: '/dash/goals' },
          { label: p?.name ?? 'Program' },
        ]}
        title={p?.name ?? 'Program'}
        subtitle={
          p ? (p.objective ? p.objective : 'No objective set') : undefined
        }
        meta={
          p ? (
            <p className="pt-1">
              <span className="inline-flex items-center rounded-full bg-gray-100 px-3 py-1 text-sm font-semibold text-gray-700">
                {fmtTerm(p.term)}
              </span>
            </p>
          ) : null
        }
        actions={
          p ? (
            <>
              {canWrite ? (
                <Link
                  href={getUriWithOrg(
                    orgslug,
                    `/dash/goals/${encodeURIComponent(programUuid)}/settings`
                  )}
                  className={linkBtn}
                >
                  <Settings aria-hidden="true" className="size-4" />
                  Settings
                </Link>
              ) : null}
              <Button
                variant="outline"
                size="sm"
                onClick={() => void download()}
                disabled={!report}
              >
                <Download aria-hidden="true" />
                Download CSV
              </Button>
            </>
          ) : null
        }
        busy={regionQ.isFetching}
      >
        {csvError ? (
          <Alert variant="destructive" className="mb-4">
            <AlertDescription>{csvError}</AlertDescription>
          </Alert>
        ) : null}
        {body}
      </GoalsFrame>
    </TooltipProvider>
  )
}
