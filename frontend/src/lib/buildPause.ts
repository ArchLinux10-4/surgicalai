/**
 * What to tell the user when a Build pauses. Credits and questions are
 * different situations; the old code showed the credit message for every
 * `build_paused` event.
 */

export type BuildPauseKind = 'credits' | 'question'

export interface BuildPauseNotice {
  kind: BuildPauseKind
  toastTitle: string
  toastBody: string
  runError: string
}

export function buildPauseKind(event: { reason?: unknown } | null | undefined): BuildPauseKind {
  return String(event?.reason || '') === 'question' ? 'question' : 'credits'
}

export function buildPauseNotice(event: { reason?: unknown } | null | undefined): BuildPauseNotice {
  if (buildPauseKind(event) === 'question') {
    return {
      kind: 'question',
      toastTitle: 'Build paused',
      toastBody: 'The agent needs your answer to continue. Answer the question above the message box.',
      runError: '',
    }
  }
  return {
    kind: 'credits',
    toastTitle: 'Credits ran out',
    toastBody: 'Add Anthropic credits and press Build to continue.',
    runError: 'Anthropic credits paused this build. Add credits and press Build again.',
  }
}

/** A question pause is a confirmed outcome of the stream, not a missing result. */
export function isConfirmedOutcome(event: { type?: unknown; reason?: unknown } | null | undefined): boolean {
  const t = String(event?.type || '')
  if (t === 'plan_coverage' || t === 'plan_failed') return true
  return t === 'build_paused' && buildPauseKind(event) === 'question'
}
