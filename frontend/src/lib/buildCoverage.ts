type Item = { filename?: string; symbol?: string; reason?: string; status?: string; result_summary?: string }

export const BUILD_STOP_REQUESTED = 'Stop requested. Waiting for the build to finish…'

/** 'done' closes the transport. Only positive, consistent coverage establishes
 * completion. A cancelled task can be absent from the server's pending list. */
export function buildCoverage(event: Record<string, any>) {
  const coverage = event.coverage
  const list = (value: unknown): Item[] => Array.isArray(value) ? value.filter(Boolean) : []
  const unfinished = list(event.tasks).filter(t => t.status !== 'done')
  const held = [...list(coverage?.pending), ...list(coverage?.missing), ...list(coverage?.skipped)]
  for (const task of unfinished) {
    if (!held.some(h => h.filename === task.filename && h.symbol === task.symbol)) {
      held.push({ ...task, reason: task.result_summary || task.status })
    }
  }
  const complete = coverage?.ok === true && !held.length && (!event.phase || event.phase === 'complete')
  const first = held[0]
  const detail = [first?.filename, first?.reason].filter(Boolean).join(': ')
  const summary = held.length ? `${held.length} step${held.length === 1 ? '' : 's'} unfinished` : 'Full coverage not confirmed'
  return { complete, held, message: complete ? '' : [summary, detail].filter(Boolean).join(' · ') }
}
