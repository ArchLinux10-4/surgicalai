/** A run with nothing pending must not be sent to /execute-task. */
export function shouldQueueAfterStart(resp: { ok?: boolean; mode?: string } | null | undefined) {
  if (resp?.ok) return false
  if (resp?.mode === 'no_tasks') return false
  return true
}