export type QaCardState =
  | { kind: 'running'; done: number; total: number; elapsedS: number; model?: string }
  | { kind: 'fixing'; round: number; rounds: number }
  | { kind: 'done' }
  | { kind: 'not_run'; reason: string }
  | { kind: 'unfinished' }
  | { kind: 'none' }

export function qaCardState(a: {
  qaStatus: string
  note: any
  progress: any
  now: number
}): QaCardState {
  if (a.note?.verdict === 'skipped') return { kind: 'not_run', reason: a.note.skipped_reason || '' }
  if (a.note) return { kind: 'done' }
  if (a.qaStatus === 'unfinished') return { kind: 'unfinished' }
  if (a.qaStatus !== 'pending') return { kind: 'none' }
  const p = a.progress
  if (p?.phase === 'fixing') return { kind: 'fixing', round: p.round ?? 1, rounds: p.rounds ?? 1 }
  return {
    kind: 'running',
    done: p?.done ?? 0,
    total: p?.total ?? 0,
    elapsedS: p?.at ? Math.max(0, Math.round((a.now - p.at) / 1000)) : 0,
    model: p?.model,
  }
}
