// Both WebSocket close and SSE EOF can arrive without a terminal event.
// Don't turn an interrupted review into a clean finish that drains the queue.
export function turnGuard(signal: AbortSignal) {
  let closed = false
  let reviewing = false
  const live = () => !closed && !signal.aborted
  return {
    live,
    progress() { reviewing = true },
    reviewed() { reviewing = false },
    finish() {
      if (!live()) return 'ignore'
      closed = true
      return reviewing ? 'interrupted' : 'done'
    },
  }
}
