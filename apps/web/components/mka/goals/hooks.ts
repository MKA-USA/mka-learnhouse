import { useQuery } from '@tanstack/react-query'
import { getCourseMetadata } from '@services/courses/courses'
import { listReportCourses } from '@services/mka/memberReport'
import { extractLessons, sameDepartment, type ChapterChoices } from './logic'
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

export function useDepartments(orgSlug: string) {
  const token = useGoalsToken()
  return useQuery({
    queryKey: goalsKeys.departments(orgSlug),
    queryFn: () => getGoalDepartments(orgSlug, token as string),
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
  chapters: ChapterChoices[]
}

/**
 * The member-wide courses of one department, with numeric ids and lessons. The goals API returns courses by uuid only,
 * so ids and lessons come from each course's own metadata.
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
      const all = await listReportCourses(orgSlug, token as string)
      const mine = all.filter(
        (c) =>
          !!department &&
          !!c.department &&
          sameDepartment(c.department, department)
      )
      return Promise.all(
        mine.map(async (c) => {
          const meta: any = await getCourseMetadata(
            c.course_uuid.replace(/^course_/, ''),
            { revalidate: 0 },
            token,
            { withUnpublishedActivities: false }
          )
          return {
            course_uuid: c.course_uuid,
            name: c.name,
            id: Number(meta?.id),
            chapters: extractLessons(meta),
          }
        })
      )
    },
    enabled: !!token && !!department && enabled,
    retry,
  })
}
