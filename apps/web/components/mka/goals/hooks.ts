import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { getAllOrgCourses } from '@services/courses/courses'
import { listReportCourses } from '@services/mka/memberReport'
import { sameDepartment } from './logic'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import {
  getGoalDepartments,
  getProgram,
  getProgramReport,
  getProgramSeries,
  getTargets,
  goalsKeys,
  GoalsApiError,
  type GoalGroup,
} from '@services/mka/goals'

/** Bearer token from the session (the same source the compliance hooks use). */
export function useGoalsToken(): string | undefined {
  const session = useLHSession() as {
    data?: { tokens?: { access_token?: string } }
  } | null
  return session?.data?.tokens?.access_token
}

export const errorStatus = (e: unknown): number | null =>
  e instanceof GoalsApiError ? e.status : null

/** 4xx is a normal answer (no access, gone): do not retry it. */
const retry = (count: number, e: unknown) => {
  const s = errorStatus(e)
  if (s && s >= 400 && s < 500) return false
  return count < 2
}

/** `term` null = the server's current term. */
export function useDepartments(orgSlug: string, term: string | null = null) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.departments(orgSlug, term),
    queryFn: () => getGoalDepartments(orgSlug, token as string, term),
    enabled: !!token,
    retry,
  })
}

export function useProgramDetail(orgSlug: string, uuid: string) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.program(orgSlug, uuid),
    queryFn: () => getProgram(orgSlug, uuid, token as string),
    enabled: !!token,
    retry,
  })
}

export function useProgramReport(
  orgSlug: string,
  uuid: string,
  asOf: string | null,
  group: GoalGroup,
  enabled = true
) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.report(orgSlug, uuid, asOf, group),
    queryFn: () =>
      getProgramReport(orgSlug, uuid, { asOf, group }, token as string),
    enabled: !!token && enabled,
    // Changing the as-of date or tab keeps the previous figures on screen (dimmed) while the new ones load.
    placeholderData: keepPreviousData,
    retry,
  })
}

export function useProgramSeries(
  orgSlug: string,
  uuid: string,
  term: string | null,
  enabled = true
) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.series(orgSlug, uuid, term),
    queryFn: () => getProgramSeries(orgSlug, uuid, term, token as string),
    enabled: !!token && enabled,
    retry,
  })
}

export function useProgramTargets(
  orgSlug: string,
  uuid: string,
  enabled = true
) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.targets(orgSlug, uuid),
    queryFn: () => getTargets(orgSlug, uuid, token as string),
    enabled: !!token && enabled,
    retry,
  })
}

export type CourseOption = {
  course_uuid: string
  name: string
  /** Numeric course id (the goals API addresses courses by it). */
  id: number
}

/**
 * The member-wide courses of one department with their numeric ids (the goals API takes numeric ids, the member-wide
 * list has uuids only, so ids come from the org course list in one call).
 */
export function useDepartmentCourses(
  orgSlug: string,
  department: string | null,
  enabled = true
) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: ['mka-goals', 'dept-courses', orgSlug, department],
    queryFn: async (): Promise<CourseOption[]> => {
      const bare = (u: string) => u.replace(/^course_/, '')
      const [member, org] = await Promise.all([
        listReportCourses(orgSlug, token as string),
        getAllOrgCourses(orgSlug, token as string),
      ])
      const ids = new Map<string, number>(
        (org as { course_uuid: string; id: number }[]).map((c) => [
          bare(c.course_uuid),
          c.id,
        ])
      )
      return member
        .filter(
          (c) =>
            !!department &&
            !!c.department &&
            sameDepartment(c.department, department)
        )
        .flatMap((c) => {
          const id = ids.get(bare(c.course_uuid))
          return id == null
            ? []
            : [{ course_uuid: c.course_uuid, name: c.name, id }]
        })
    },
    enabled: !!token && !!department && enabled,
    retry,
  })
}
