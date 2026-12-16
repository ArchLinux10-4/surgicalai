/**
 * An approval card is only useful while the run that asked for it is alive. When a run
 * ends (done, Stop, switching away, lost connection) nobody is waiting for the answer
 * any more, so its card must go. Approval requests no longer expire on their own.
 */

type Streams = Record<string, { isStreaming: boolean } | undefined>

/** Sessions whose run was streaming before and is not now. */
export function sessionsThatStopped(prev: Streams, next: Streams): string[] {
  return Object.keys(prev).filter(sid => prev[sid]?.isStreaming && !next[sid]?.isStreaming)
}

/** Keeps the slot unless it belongs to one of the stopped sessions. */
export function keepUnlessStopped<T extends { sessionId: string } | null>(slot: T, stopped: string[]): T | null {
  return slot && stopped.includes(slot.sessionId) ? null : slot
}
