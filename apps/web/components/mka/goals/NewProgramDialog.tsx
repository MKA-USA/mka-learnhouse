'use client'
import React, { useState } from 'react'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import { Plus } from 'lucide-react'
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
import { Alert, AlertDescription } from '@components/ui/alert'
import { Input } from '@components/ui/input'
import { Label } from '@components/ui/label'
import { Textarea } from '@components/ui/textarea'
import { getUriWithOrg } from '@services/config/config'
import { createProgram, goalsKeys, GoalsApiError } from '@services/mka/goals'
import { useDepartmentCourses, useGoalsToken } from './hooks'
import { MEMBER_COURSES_HELP } from './format'
import { MemberCoursesLink } from './MemberCoursesLink'
import { termOf } from './logic'
import { PORTAL_PRIVACY_CLASSES } from '@components/mka/PrivacyBoundary'

export function NewProgramDialog({
  orgslug,
  department,
  departmentName,
  canManageMemberCourses = false,
}: {
  orgslug: string
  /** Department key the program is created in. */
  department: string
  departmentName: string
  /** From the departments response: shows the link to where member-wide courses are set. */
  canManageMemberCourses?: boolean
}) {
  const token = useGoalsToken()
  const router = useRouter()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [objective, setObjective] = useState('')
  const [picked, setPicked] = useState<number[]>([])
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const courses = useDepartmentCourses(orgslug, department, open)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!token || !name.trim()) return
    setSaving(true)
    setError(null)
    try {
      const p = await createProgram(
        orgslug,
        {
          department,
          term: termOf(new Date().toISOString().slice(0, 10)), // UTC, like the server's term_of
          name: name.trim(),
          objective: objective.trim() || null,
          course_ids: picked,
        },
        token
      )
      await qc.invalidateQueries({ queryKey: goalsKeys.all })
      setOpen(false)
      router.push(
        getUriWithOrg(
          orgslug,
          `/dash/goals/${encodeURIComponent(p.program_uuid)}/settings`
        )
      )
    } catch (err) {
      setError(
        err instanceof GoalsApiError && err.detail
          ? err.detail
          : "Couldn't create the program. Check the details and try again."
      )
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" disabled={!token}>
          <Plus aria-hidden="true" />
          New program
        </Button>
      </DialogTrigger>
      <DialogContent className={PORTAL_PRIVACY_CLASSES}>
        <form onSubmit={submit} className="space-y-4">
          <DialogHeader>
            <DialogTitle>New program</DialogTitle>
            <DialogDescription>
              A program groups {departmentName} courses so you can track them by
              quarter. You set milestones and targets next.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="goal-name">Name</Label>
            <Input
              id="goal-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={200}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="goal-objective">Objective</Label>
            <Textarea
              id="goal-objective"
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              rows={2}
              placeholder="What this program should achieve this year"
            />
          </div>
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">Courses</legend>
            {courses.isPending ? (
              <p className="text-sm text-gray-500">Loading courses…</p>
            ) : courses.error ? (
              <p className="text-sm text-gray-500">
                Couldn&apos;t load courses. You can add them in settings.
              </p>
            ) : (courses.data ?? []).length === 0 ? (
              <p className="text-sm text-gray-500">
                No member-wide courses for {departmentName} yet.{' '}
                {MEMBER_COURSES_HELP}
                <MemberCoursesLink
                  orgslug={orgslug}
                  show={canManageMemberCourses}
                />
              </p>
            ) : (
              (courses.data ?? []).map((c) => (
                <label
                  key={c.course_uuid}
                  className="flex items-center gap-2 text-sm"
                >
                  <Checkbox
                    checked={picked.includes(c.id)}
                    onCheckedChange={(v) =>
                      setPicked((p) =>
                        v === true ? [...p, c.id] : p.filter((x) => x !== c.id)
                      )
                    }
                  />
                  {c.name}
                </label>
              ))
            )}
          </fieldset>
          {error ? (
            <Alert variant="destructive">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          ) : null}
          <DialogFooter>
            <Button type="submit" disabled={saving || !name.trim()}>
              {saving ? 'Creating…' : 'Create program'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
