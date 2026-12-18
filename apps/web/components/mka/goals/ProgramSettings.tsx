'use client'
import React, { useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import Link from 'next/link'
import { ArrowDown, ArrowUp, CheckCircle2, Circle, Trash2 } from 'lucide-react'
import { Alert, AlertDescription } from '@components/ui/alert'
import { Button } from '@components/ui/button'
import { Checkbox } from '@components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@components/ui/dialog'
import { Input } from '@components/ui/input'
import { Label } from '@components/ui/label'
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@components/ui/select'
import { Textarea } from '@components/ui/textarea'
import { getUriWithOrg } from '@services/config/config'
import {
  addMilestone,
  copyProgram,
  deleteMilestone,
  deleteProgram,
  goalsKeys,
  GoalsApiError,
  putTargets,
  renameMilestone,
  updateProgram,
  type GoalLesson,
  type ProgramDetail,
  type TargetInput,
} from '@services/mka/goals'
import {
  useDepartmentCourses,
  useGoalsToken,
  useProgramDetail,
  useProgramReport,
  useProgramSeries,
  useProgramTargets,
} from './hooks'
import { fmtTerm, MEMBER_COURSES_HELP } from './format'
import { MemberCoursesLink } from './MemberCoursesLink'
import { moveItem, setupChecklist, type SetupState } from './logic'
import {
  GoalsErrorState,
  GoalsFrame,
  NotAllowedState,
  PageLoading,
} from './states'
import { TargetsGrid, type TargetsFigures } from './TargetsGrid'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'

const MAX_MILESTONES = 10
const NO_SCORES =
  'Scores appear only for graded assignments (auto-graded quizzes). Quiz blocks inside lessons are not scored.'
const bare = (u: string) => u.replace(/^course_/, '')

const Card = ({
  id,
  title,
  hint,
  children,
}: {
  id: string
  title: string
  hint?: string
  children: React.ReactNode
}) => (
  <section
    aria-labelledby={id}
    className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
  >
    <h3 id={id} className="text-base font-bold text-gray-900">
      {title}
    </h3>
    {hint ? (
      <p className="mb-3 text-sm text-gray-500">{hint}</p>
    ) : (
      <div className="mb-3" />
    )}
    {children}
  </section>
)

/** A labelled group of settings cards, ordered by the job: set the goal, say what counts, manage the program. */
const Group = ({
  id,
  title,
  children,
}: {
  id: string
  title: string
  children: React.ReactNode
}) => (
  <section aria-labelledby={id} className="space-y-4">
    <h2 id={id} className="text-sm font-semibold text-gray-700">
      {title}
    </h2>
    {children}
  </section>
)

const utcToday = () => new Date().toISOString().slice(0, 10)

/** Setup checklist: each row links to the card it is about. Replaced by one muted line once every required step is done. */
function SetupCard({ state }: { state: SetupState }) {
  if (state.complete)
    return <p className="text-sm text-gray-500">Setup complete.</p>
  return (
    <section
      aria-labelledby="setup"
      className="rounded-xl bg-white p-4 nice-shadow sm:p-5"
    >
      <h2 id="setup" className="text-base font-bold text-gray-900">
        Setup
      </h2>
      <p className="mb-3 text-sm text-gray-500">
        {state.requiredDone} of {state.requiredTotal} required steps done
      </p>
      <ul className="space-y-1.5">
        {state.steps.map((st) => (
          <li key={st.key}>
            <Link
              href={`#${st.anchor}`}
              className="inline-flex items-center gap-2 rounded-sm text-sm text-gray-800 hover:underline focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
            >
              {st.done ? (
                <CheckCircle2
                  aria-hidden="true"
                  className="size-4 text-green-600"
                />
              ) : (
                <Circle aria-hidden="true" className="size-4 text-gray-400" />
              )}
              {st.label}
              <span className="sr-only"> ({st.done ? 'done' : 'to do'})</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}

/** Lessons grouped by course and chapter, in program order. */
function groupLessons(lessons: GoalLesson[]) {
  const out: { key: string; label: string; lessons: GoalLesson[] }[] = []
  for (const l of lessons) {
    const last = out[out.length - 1]
    const key = `${l.course_id}|${l.chapter_name}`
    if (last && last.key === key) last.lessons.push(l)
    else out.push({ key, label: l.chapter_name, lessons: [l] })
  }
  return out
}

const msg = (e: unknown, fallback: string) =>
  e instanceof GoalsApiError && e.detail ? e.detail : fallback

export default function ProgramSettings({
  orgslug,
  programUuid,
}: {
  orgslug: string
  programUuid: string
}) {
  const token = useGoalsToken()
  const detail = useProgramDetail(orgslug, programUuid)
  const p = detail.data
  const writable = p?.can_write === true
  const targetsQ = useProgramTargets(orgslug, programUuid, writable)
  const courseOpts = useDepartmentCourses(
    orgslug,
    p?.department ?? null,
    writable
  )
  // Current figures give the targets grid its context. They are optional: the grid works without them.
  const reportQ = useProgramReport(
    orgslug,
    programUuid,
    null,
    'national',
    writable
  )
  const seriesQ = useProgramSeries(
    orgslug,
    programUuid,
    p?.term ?? null,
    writable
  )
  const figures: TargetsFigures = {
    national: reportQ.data?.national ?? null,
    points: seriesQ.data?.points ?? [],
    failed: !!reportQ.error || !!seriesQ.error,
  }
  const setup: SetupState | null =
    p && targetsQ.data
      ? setupChecklist({
          objective: p.objective,
          courseCount: p.courses.length,
          milestoneCount: p.milestones.length,
          targets: targetsQ.data,
          term: p.term,
          today: utcToday(),
        })
      : null

  let body: React.ReactNode
  if (!token || detail.isPending)
    body = <PageLoading label="Loading program settings" />
  else if (detail.error)
    body = (
      <GoalsErrorState
        error={detail.error}
        onRetry={() => void detail.refetch()}
      />
    )
  else if (!p || !p.can_write) body = <NotAllowedState />
  else
    body = (
      <div className="space-y-6">
        {setup ? <SetupCard state={setup} /> : null}
        <Group id="group-goal" title="Goal">
          <DetailsCard
            key={`d-${p.name}-${p.objective ?? ''}`}
            orgslug={orgslug}
            p={p}
          />
          <Card
            id="targets"
            title="Targets"
            hint="What you aim for at the end of each quarter. Leave a cell blank for no target."
          >
            {targetsQ.isPending ? (
              <div
                className="h-32 animate-pulse rounded-lg bg-gray-100"
                role="status"
                aria-label="Loading targets"
              />
            ) : targetsQ.error ? (
              <GoalsErrorState
                error={targetsQ.error}
                onRetry={() => void targetsQ.refetch()}
              />
            ) : (
              <TargetsSection
                key={
                  JSON.stringify(targetsQ.data) +
                  p.milestones.map((m) => m.id).join() +
                  p.assessments.map((a) => a.id).join()
                }
                orgslug={orgslug}
                p={p}
                targets={targetsQ.data ?? []}
                figures={figures}
              />
            )}
          </Card>
        </Group>
        <Group id="group-counts" title="What counts">
          <CoursesCard
            key={`c-${p.courses.map((c) => c.course_uuid).join()}-${courseOpts.data?.length ?? 'x'}`}
            orgslug={orgslug}
            p={p}
            options={courseOpts.data}
            loading={courseOpts.isLoading}
            failed={!!courseOpts.error}
          />
          <MilestonesCard orgslug={orgslug} p={p} />
          <Card
            id="assessments"
            title="Assessments"
            hint="Graded assignments in this program's courses. Their pass marks are set on each assignment."
          >
            {p.assessments.length === 0 ? (
              <p className="text-sm text-gray-600">{NO_SCORES}</p>
            ) : (
              <ul className="list-disc space-y-1 ps-5 text-sm text-gray-800">
                {p.assessments.map((a) => (
                  <li key={a.id}>
                    {a.name}{' '}
                    <span className="text-gray-400">
                      · pass mark {a.pass_threshold}%
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </Group>
        <Group id="group-manage" title="Manage">
          <NextTermCard orgslug={orgslug} p={p} />
          <DangerCard orgslug={orgslug} p={p} />
        </Group>
      </div>
    )

  return (
    <GoalsFrame
      crumbs={[
        { label: 'Department goals', href: '/dash/goals' },
        {
          label: p?.name ?? 'Program',
          href: `/dash/goals/${encodeURIComponent(programUuid)}`,
        },
        { label: 'Settings' },
      ]}
      title="Program settings"
      subtitle={p ? `${p.name} · ${fmtTerm(p.term)}` : undefined}
      busy={detail.isFetching}
    >
      {body}
    </GoalsFrame>
  )
}

function useSave() {
  const token = useGoalsToken()
  const qc = useQueryClient()
  return {
    token: token as string,
    done: () => qc.invalidateQueries({ queryKey: goalsKeys.all }),
  }
}

function Feedback({ error, ok }: { error: string | null; ok?: string | null }) {
  return error ? (
    <Alert variant="destructive" className="mt-3">
      <AlertDescription>{error}</AlertDescription>
    </Alert>
  ) : ok ? (
    <p role="status" className="mt-3 text-sm text-gray-600">
      {ok}
    </p>
  ) : null
}

function DetailsCard({ orgslug, p }: { orgslug: string; p: ProgramDetail }) {
  const { token, done } = useSave()
  const [name, setName] = useState(p.name)
  const [objective, setObjective] = useState(p.objective ?? '')
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)
  const save = async () => {
    setError(null)
    setOk(null)
    try {
      await updateProgram(
        orgslug,
        p.program_uuid,
        { name: name.trim(), objective: objective.trim() },
        token
      )
      await done()
      setOk('Details saved.')
    } catch (e) {
      setError(msg(e, "Couldn't save details."))
    }
  }
  return (
    <Card id="details" title="Details">
      <div className="space-y-3">
        <div className="space-y-1.5">
          <Label htmlFor="set-name">Name</Label>
          <Input
            id="set-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={200}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="set-objective">Objective</Label>
          <Textarea
            id="set-objective"
            value={objective}
            onChange={(e) => setObjective(e.target.value)}
            rows={2}
          />
        </div>
        <Button onClick={() => void save()} disabled={!name.trim()}>
          Save details
        </Button>
      </div>
      <Feedback error={error} ok={ok} />
    </Card>
  )
}

function CoursesCard({
  orgslug,
  p,
  options,
  loading,
  failed,
}: {
  orgslug: string
  p: ProgramDetail
  options: { course_uuid: string; name: string; id: number }[] | undefined
  loading: boolean
  failed: boolean
}) {
  const { token, done } = useSave()
  const [order, setOrder] = useState<string[]>(() =>
    p.courses.map((c) => bare(c.course_uuid))
  )
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)
  // `key` on this card remounts it when the saved course list changes; selected courses sort first, in program order.
  const all = useMemo(() => {
    const byUuid = new Map((options ?? []).map((o) => [bare(o.course_uuid), o]))
    const picked = order
      .map((u) => byUuid.get(u))
      .filter((o): o is NonNullable<typeof o> => !!o)
    const rest = (options ?? []).filter(
      (o) => !order.includes(bare(o.course_uuid))
    )
    // Courses already in the program that the list can't resolve (no longer member-wide, or hidden from this viewer)
    // stay in the program on save instead of silently dropping out.
    const known = new Set((options ?? []).map((o) => o.id))
    const keepIds = p.course_ids.filter((id) => !known.has(id))
    const keepNames = p.courses
      .filter((c) => !byUuid.has(bare(c.course_uuid)))
      .map((c) => c.name)
    return { picked, rest, keepIds, keepNames }
  }, [options, order, p.course_ids, p.courses])
  const save = async () => {
    setError(null)
    setOk(null)
    try {
      await updateProgram(
        orgslug,
        p.program_uuid,
        { course_ids: [...all.picked.map((o) => o.id), ...all.keepIds] },
        token
      )
      await done()
      setOk('Courses saved.')
    } catch (e) {
      setError(msg(e, "Couldn't save courses."))
    }
  }
  return (
    <Card
      id="courses"
      title="Courses"
      hint="Member-wide courses of this department. Their order sets the lesson order that milestones follow."
    >
      {loading ? (
        <div
          className="h-16 animate-pulse rounded-lg bg-gray-100"
          role="status"
          aria-label="Loading courses"
        />
      ) : failed ? (
        <p className="text-sm text-gray-500">
          Couldn&apos;t load the course list. Reload to try again.
        </p>
      ) : (options ?? []).length === 0 ? (
        <p className="text-sm text-gray-500">
          This department has no member-wide courses yet. {MEMBER_COURSES_HELP}
          <MemberCoursesLink
            orgslug={orgslug}
            show={p.can_manage_member_courses}
          />
        </p>
      ) : (
        <>
          <ul className="space-y-1.5">
            {all.picked.map((o, i) => (
              <li
                key={o.course_uuid}
                className="flex items-center gap-2 text-sm"
              >
                <Checkbox
                  aria-label={`Include ${o.name}`}
                  checked
                  onCheckedChange={() =>
                    setOrder((s) => s.filter((u) => u !== bare(o.course_uuid)))
                  }
                />
                <span className="min-w-0 flex-1">{o.name}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Move ${o.name} up`}
                  disabled={i === 0}
                  onClick={() => setOrder((s) => moveItem(s, i, i - 1))}
                >
                  <ArrowUp aria-hidden="true" />
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Move ${o.name} down`}
                  disabled={i === all.picked.length - 1}
                  onClick={() => setOrder((s) => moveItem(s, i, i + 1))}
                >
                  <ArrowDown aria-hidden="true" />
                </Button>
              </li>
            ))}
            {all.keepNames.map((n) => (
              <li
                key={`keep-${n}`}
                className="flex items-center gap-2 text-sm text-gray-600"
              >
                <Checkbox
                  aria-label={`${n} stays in the program`}
                  checked
                  disabled
                />
                <span>
                  {n}{' '}
                  <span className="text-xs text-gray-400">
                    (not in the member-wide list; stays in the program)
                  </span>
                </span>
              </li>
            ))}
            {all.rest.map((o) => (
              <li
                key={o.course_uuid}
                className="flex items-center gap-2 text-sm text-gray-600"
              >
                <Checkbox
                  aria-label={`Include ${o.name}`}
                  checked={false}
                  onCheckedChange={() =>
                    setOrder((s) => [...s, bare(o.course_uuid)])
                  }
                />
                <span>{o.name}</span>
              </li>
            ))}
          </ul>
          <Button className="mt-3" onClick={() => void save()}>
            Save courses
          </Button>
        </>
      )}
      <Feedback error={error} ok={ok} />
    </Card>
  )
}

function MilestonesCard({ orgslug, p }: { orgslug: string; p: ProgramDetail }) {
  const { token, done } = useSave()
  const [lesson, setLesson] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const groups = useMemo(() => groupLessons(p.lessons), [p.lessons])
  const lessonName = (id: string) =>
    p.lessons.find((l) => String(l.activity_id) === id)?.name ?? ''
  const run = async (fn: () => Promise<unknown>, fallback: string) => {
    setError(null)
    try {
      await fn()
      await done()
    } catch (e) {
      setError(msg(e, fallback))
    }
  }
  const full = p.milestones.length >= MAX_MILESTONES
  return (
    <Card
      id="milestones"
      title="Milestones"
      hint={`A milestone is a lesson that marks real progress, for example the last lesson of Part 1. Reports show how many members reached each one. Up to ${MAX_MILESTONES} milestones.`}
    >
      {p.milestones.length === 0 ? (
        <p className="mb-3 text-sm text-gray-500">
          No milestones yet. Pick a lesson below to add the first one.
        </p>
      ) : (
        <ul className="mb-4 space-y-2">
          {p.milestones.map((m) => (
            <MilestoneRow
              key={`${m.id}-${m.name}`}
              name={m.name}
              note={
                m.valid
                  ? m.anchor_name
                    ? `Lesson: ${m.anchor_name}`
                    : ''
                  : 'Lesson no longer in the program'
              }
              onRename={(n) =>
                run(
                  () =>
                    renameMilestone(orgslug, p.program_uuid, m.id, n, token),
                  "Couldn't rename the milestone."
                )
              }
              onDelete={() =>
                run(
                  () => deleteMilestone(orgslug, p.program_uuid, m.id, token),
                  "Couldn't delete the milestone."
                )
              }
            />
          ))}
        </ul>
      )}
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1.5">
          <Label htmlFor="ms-lesson">Lesson</Label>
          <Select
            value={lesson}
            onValueChange={(v) => {
              setLesson(v)
              if (!name) setName(lessonName(v))
            }}
          >
            <SelectTrigger id="ms-lesson" className="h-9 w-72 bg-white">
              <SelectValue placeholder="Choose a lesson" />
            </SelectTrigger>
            <SelectContent className={PORTAL_PRIVACY_CLASSES}>
              {groups.map((g) => (
                <SelectGroup key={g.key}>
                  <SelectLabel>{g.label}</SelectLabel>
                  {g.lessons.map((l) => (
                    <SelectItem
                      key={l.activity_id}
                      value={String(l.activity_id)}
                    >
                      {l.name}
                    </SelectItem>
                  ))}
                </SelectGroup>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="ms-name">Milestone name</Label>
          <Input
            id="ms-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={200}
            className="w-64"
          />
        </div>
        <Button
          disabled={!lesson || !name.trim() || full}
          onClick={() =>
            void run(async () => {
              await addMilestone(
                orgslug,
                p.program_uuid,
                { name: name.trim(), anchor_activity_id: Number(lesson) },
                token
              )
              setLesson('')
              setName('')
            }, "Couldn't add the milestone.")
          }
        >
          Add milestone
        </Button>
      </div>
      {full ? (
        <p className="mt-2 text-sm text-gray-500">
          Up to {MAX_MILESTONES} milestones. Delete one to add another.
        </p>
      ) : !lesson || !name.trim() ? (
        <p className="mt-2 text-sm text-gray-500">
          {!lesson && !name.trim()
            ? 'Choose a lesson and give the milestone a name to add it.'
            : !lesson
              ? 'Choose a lesson to add the milestone.'
              : 'Give the milestone a name to add it.'}
        </p>
      ) : null}
      <Feedback error={error} />
    </Card>
  )
}

function MilestoneRow({
  name,
  note,
  onRename,
  onDelete,
}: {
  name: string
  note: string
  onRename: (_name: string) => void
  onDelete: () => void
}) {
  const [v, setV] = useState(name)
  return (
    <li className="flex flex-wrap items-center gap-2">
      <Input
        aria-label="Milestone name"
        value={v}
        onChange={(e) => setV(e.target.value)}
        className="h-8 w-64"
        maxLength={200}
      />
      <Button
        variant="outline"
        size="sm"
        disabled={!v.trim() || v.trim() === name}
        onClick={() => onRename(v.trim())}
      >
        Rename
      </Button>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Delete milestone ${name}`}
        onClick={onDelete}
      >
        <Trash2 aria-hidden="true" />
      </Button>
      {note ? <span className="text-xs text-gray-500">{note}</span> : null}
    </li>
  )
}

function TargetsSection({
  orgslug,
  p,
  targets,
  figures,
}: {
  orgslug: string
  p: ProgramDetail
  targets: import('@services/mka/goals').GoalTarget[]
  figures: TargetsFigures
}) {
  const { token, done } = useSave()
  return (
    <TargetsGrid
      targets={targets}
      milestones={p.milestones.filter((m) => m.valid)}
      assessments={p.assessments}
      figures={figures}
      onSave={async (t: TargetInput[]) => {
        await putTargets(orgslug, p.program_uuid, t, token)
        await done()
      }}
    />
  )
}

function NextTermCard({ orgslug, p }: { orgslug: string; p: ProgramDetail }) {
  const { token, done } = useSave()
  const router = useRouter()
  const [error, setError] = useState<string | null>(null)
  return (
    <Card
      id="next"
      title="Next term"
      hint="Copies this program's courses and milestones into the next term. Targets are not copied."
    >
      <Button
        variant="outline"
        onClick={async () => {
          setError(null)
          try {
            const next = await copyProgram(orgslug, p.program_uuid, token)
            await done()
            router.push(
              getUriWithOrg(
                orgslug,
                `/dash/goals/${encodeURIComponent(next.program_uuid)}/settings`
              )
            )
          } catch (e) {
            setError(msg(e, "Couldn't copy the program."))
          }
        }}
      >
        Copy to next term
      </Button>
      <Feedback error={error} />
    </Card>
  )
}

function DangerCard({ orgslug, p }: { orgslug: string; p: ProgramDetail }) {
  const { token, done } = useSave()
  const router = useRouter()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <Card id="danger" title="Delete program">
      <p className="mb-3 text-sm text-gray-600">
        Deleting this program stops its reports. Members and course progress are
        not affected.
      </p>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogTrigger asChild>
          <Button variant="destructive">Delete program</Button>
        </DialogTrigger>
        <DialogContent className={PORTAL_PRIVACY_CLASSES}>
          <DialogHeader>
            <DialogTitle>Delete {p.name}?</DialogTitle>
            <DialogDescription>
              Its reports, milestones and targets stop. This can&apos;t be
              undone. Members and course progress are not affected.
            </DialogDescription>
          </DialogHeader>
          <Feedback error={error} />
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Keep program
            </Button>
            <Button
              variant="destructive"
              onClick={async () => {
                setError(null)
                try {
                  await deleteProgram(orgslug, p.program_uuid, token)
                  await done()
                  router.push(getUriWithOrg(orgslug, '/dash/goals'))
                } catch (e) {
                  setError(msg(e, "Couldn't delete the program."))
                }
              }}
            >
              Delete program
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}
