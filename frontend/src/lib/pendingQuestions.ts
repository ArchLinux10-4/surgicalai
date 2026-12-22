/**
 * Pending clarifying questions, kept per chat session. The store used one
 * global slot, so a question from a background Build could appear in another
 * chat. Pure helpers; the store and the panels use them.
 */
import type { PlanQuestion } from './planQuestions.ts'

export type QuestionOrigin = 'plan' | 'edit' | 'build'

export interface PendingEntry {
  questions: PlanQuestion[]
  origin: QuestionOrigin
  decisionId?: string
  runId?: string
}

export type PendingMap = Record<string, PendingEntry>

export function normalizeOrigin(value: unknown): QuestionOrigin {
  return value === 'edit' || value === 'build' ? value : 'plan'
}

export function setPending(map: PendingMap, sessionId: string, entry: PendingEntry): PendingMap {
  if (!sessionId || !entry.questions.length) return map
  return { ...map, [sessionId]: entry }
}

export function clearPending(map: PendingMap, sessionId: string): PendingMap {
  if (!sessionId || !(sessionId in map)) return map
  const next = { ...map }
  delete next[sessionId]
  return next
}

/**
 * Plan questions belong to Plan mode (their answer is a Plan turn). Edit and
 * Build questions are answered in any mode, because the answer resumes the
 * Edit or Build that asked.
 */
export function shouldShowQuestions(
  entry: PendingEntry | null | undefined,
  mode: string,
  isStreaming: boolean,
): boolean {
  if (!entry || !entry.questions.length || isStreaming) return false
  return entry.origin === 'plan' ? mode === 'plan' : true
}

/** Build the request field that ties an answer to the decision that asked. */
export function answerTo(entry: PendingEntry | null | undefined): { decisionId: string; runId?: string } | undefined {
  if (!entry || entry.origin !== 'build' || !entry.decisionId) return undefined
  return { decisionId: entry.decisionId, ...(entry.runId ? { runId: entry.runId } : {}) }
}

/** Rebuild the open card from the last saved message (reload, reattach, chat switch). */
export function entryFromMessage(msg: any, normalize: (raw: unknown) => PlanQuestion[] | null): PendingEntry | null {
  if (!msg || msg.role !== 'assistant') return null
  const questions = normalize(msg._plan_questions)
  if (!questions || !questions.length) return null
  const pause = msg._build_pause
  if (pause && typeof pause === 'object') {
    // An answered or stale pause is history, not an open question.
    if (pause.status && pause.status !== 'open') return null
    return { questions, origin: 'build', decisionId: String(pause.decision_id || ''), runId: String(pause.run_id || '') }
  }
  return { questions, origin: normalizeOrigin(msg._question_origin) }
}

/** The card to show for a session: the live event first, else the saved message. */
export function activeEntry(
  map: PendingMap,
  sessionId: string | null | undefined,
  lastMessage: any,
  normalize: (raw: unknown) => PlanQuestion[] | null,
): PendingEntry | null {
  if (sessionId && map[sessionId]) return map[sessionId]
  return entryFromMessage(lastMessage, normalize)
}
