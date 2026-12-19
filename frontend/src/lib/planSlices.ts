/** One plan document per chat session. Events never touch another session's slice. */

import type { PlanPhase, PlanTask } from '../types'
import { buildCoverage } from './buildCoverage.ts'
import type { PlanFolder } from './planContinueTarget.ts'
import { asPlanStatus, noteFromPlanEvent, type PlanStatus, type PlanUpdateNote } from './planUpdateNote.ts'

export interface PlanSlice {
  planId: string | null
  sessionId: string
  runId: string | null
  phase: PlanPhase
  tasks: PlanTask[]
  markdown: string
  title: string
  version: number | null
  orphaned: boolean
  chatTitle: string
  missingFiles: string[]
  /** Folder a deleted chat's plan was written for. Absent for plans with none saved. */
  folder?: PlanFolder | null
  /** Live stage while a Plan turn runs (reviewing, updating, saving). Null otherwise. */
  status: PlanStatus | null
  /** What the most recent Plan turn did to the plan, from the server. */
  lastUpdate: PlanUpdateNote | null
  lastUpdateAt: number | null
}

export interface PlanPayload {
  plan_id?: string | null
  run_id?: string | null
  phase?: string | null
  tasks?: PlanTask[]
  markdown?: string
  title?: string
  version?: number | null
  orphaned?: boolean
  chat_title?: string
  missing_files?: string[]
  repository_id?: string | null
  repository_name?: string | null
  repository_available?: boolean | null
}

export function emptyPlanSlice(sessionId: string): PlanSlice {
  return {
    planId: null,
    sessionId,
    runId: null,
    phase: 'idle',
    tasks: [],
    markdown: '',
    title: 'Plan',
    version: null,
    orphaned: false,
    chatTitle: '',
    missingFiles: [],
    status: null,
    lastUpdate: null,
    lastUpdateAt: null,
  }
}

function asPhase(value: unknown, fallback: PlanPhase): PlanPhase {
  if (value === 'idle' || value === 'ready' || value === 'implementing' || value === 'complete' || value === 'blocked') {
    return value
  }
  return fallback
}

function docPatch(slice: PlanSlice, event: any): Partial<PlanSlice> {
  const patch: Partial<PlanSlice> = {}
  if (typeof event.markdown === 'string') patch.markdown = event.markdown
  if (typeof event.title === 'string' && event.title) patch.title = event.title
  if (event.version != null && Number.isFinite(Number(event.version))) {
    patch.version = Number(event.version)
  }
  if (typeof event.plan_id === 'string' && event.plan_id) patch.planId = event.plan_id
  return patch
}

function keepDelivered(prev: PlanTask[], incoming: PlanTask[]): PlanTask[] {
  return incoming.map((task) => {
    const old = prev.find((row) =>
      (row.filename || '') === (task.filename || '') &&
      (row.symbol || '') === (task.symbol || ''),
    )
    if (!old?.delivered) return task
    return {
      ...task,
      added: old.added,
      removed: old.removed,
      diff: old.diff,
      delivered: true,
    }
  })
}

/** Apply one plan SSE event. plan_questions and plan_missing do not change the slice. */
export function applyPlanEventToSlice(slice: PlanSlice, event: any): PlanSlice {
  if (!event || typeof event !== 'object') return slice
  const t = event.type
  if (t === 'plan_step' && event.task_id) {
    const tasks = slice.tasks.map((task) =>
      task.id === event.task_id
        ? { ...task, status: event.status || task.status }
        : task,
    )
    const implementing = tasks.some((task) => task.status === 'running')
    return {
      ...slice,
      tasks,
      runId: event.run_id || slice.runId,
      phase: implementing ? 'implementing' : slice.phase,
    }
  }
  if (t === 'plan_step_result') {
    return {
      ...slice,
      tasks: slice.tasks.map((task) => {
        const sameFile = (task.filename || '') === (event.filename || '')
        const sameSymbol = (task.symbol || '') === (event.symbol || '')
        if (!sameFile || !sameSymbol) return task
        return {
          ...task,
          added: Number(event.added) || 0,
          removed: Number(event.removed) || 0,
          diff: typeof event.diff === 'string' ? event.diff : '',
          delivered: true,
        }
      }),
    }
  }
  if (t === 'plan_questions') return slice
  if (t === 'plan_status') return { ...slice, status: asPlanStatus(event) }
  if (t === 'plan_missing') {
    return { ...slice, status: null, lastUpdate: noteFromPlanEvent(event), lastUpdateAt: Date.now() }
  }
  const patch = docPatch(slice, event)
  if (t === 'plan_ready' || t === 'plan_updated' || t === 'plan_coverage' || t === 'plan_failed') {
    const incoming = Array.isArray(event.tasks) ? event.tasks : []
    const tasks = (t === 'plan_coverage' || t === 'plan_failed')
      ? keepDelivered(slice.tasks, incoming)
      : incoming
    const note = (t === 'plan_ready' || t === 'plan_updated') ? noteFromPlanEvent(event) : null
    return {
      ...slice,
      ...patch,
      runId: event.run_id || null,
      tasks,
      phase: t === 'plan_coverage' && event.phase === 'complete' && !buildCoverage(event).complete
        ? 'blocked' : asPhase(event.phase, 'ready'),
      status: null,
      ...(note ? { lastUpdate: note, lastUpdateAt: Date.now() } : {}),
    }
  }
  if (t === 'plan_unchanged' || t === 'plan_locked') {
    const note = noteFromPlanEvent(event)
    return {
      ...slice,
      ...patch,
      runId: event.run_id || null,
      tasks: Array.isArray(event.tasks) ? event.tasks : [],
      phase: asPhase(event.phase, t === 'plan_locked' ? 'implementing' : 'ready'),
      status: null,
      ...(note ? { lastUpdate: note, lastUpdateAt: Date.now() } : {}),
    }
  }
  return slice
}

export function sliceFromPayload(sessionId: string, payload: PlanPayload | null | undefined): PlanSlice {
  const base = emptyPlanSlice(sessionId)
  if (!payload) return base
  const tasks = Array.isArray(payload.tasks) ? payload.tasks : []
  const hasDoc = !!(payload.markdown || '').trim()
  let phase = asPhase(payload.phase, tasks.length || hasDoc ? 'ready' : 'idle')
  if (phase === 'idle' && (tasks.length || hasDoc)) phase = 'ready'
  return {
    ...base,
    planId: payload.plan_id || null,
    runId: payload.run_id || null,
    phase,
    tasks,
    markdown: payload.markdown || '',
    title: payload.title || 'Plan',
    version: payload.version ?? null,
    orphaned: !!payload.orphaned,
    chatTitle: payload.chat_title || '',
    missingFiles: Array.isArray(payload.missing_files) ? payload.missing_files : [],
    folder: payload.repository_id
      ? {
          id: payload.repository_id,
          name: payload.repository_name || '',
          available: !!payload.repository_available,
        }
      : null,
  }
}

function norm(text: string | undefined): string {
  return (text || '').replace(/\s+/g, ' ').trim()
}

/** True when what the screen holds is what the server saved. */
export function planMatchesServer(
  slice: Pick<PlanSlice, 'version' | 'markdown' | 'tasks'> | undefined,
  server: PlanPayload | null | undefined,
): boolean {
  if (!slice || !server) return false
  if ((slice.version ?? null) !== (server.version ?? null)) return false
  if (norm(slice.markdown) !== norm(server.markdown)) return false
  return (slice.tasks || []).length === (server.tasks || []).length
}
