import type { PlanPhase, PlanTask } from '../types'

export type BuildGate = { ok: true; runId: string } | { ok: false; reason: string }

export function canStartBuild(i: {
  sessionId: string | null
  runId: string | null
  tasks: PlanTask[]
  phase: PlanPhase
  inFlightSessions: ReadonlySet<string>
  orphaned?: boolean
}): BuildGate {
  if (i.orphaned) {
    return { ok: false, reason: 'This plan\'s chat was deleted. Use "Continue in new chat".' }
  }
  if (!i.sessionId) return { ok: false, reason: 'Open a chat first.' }
  const runId = i.runId || i.tasks.find((t) => t.run_id)?.run_id || ''
  if (!runId) {
    return { ok: false, reason: 'This plan has no run yet. Ask for the plan again.' }
  }
  if (i.inFlightSessions.has(i.sessionId) || i.phase === 'implementing') {
    return { ok: false, reason: 'A build is already running in this chat.' }
  }
  return { ok: true, runId }
}