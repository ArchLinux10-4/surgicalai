/** Leaf observer for the three chat streams. No imports. A listener cannot break a stream. */

export type TapMeta =
  | { kind: 'smart'; mode?: string; message?: string }
  | { kind: 'task'; taskId?: string; runId?: string }
  | { kind: 'plan'; runId?: string; title?: string }

export type TapEndReason = 'done' | 'aborted' | 'error'

export type TapEvent =
  | { type: 'start'; sessionId: string; meta: TapMeta; streamSeq: number }
  | { type: 'chunk'; sessionId: string; chunk: unknown; streamSeq: number }
  | { type: 'end'; sessionId: string; reason: TapEndReason; streamSeq: number }

export interface TapHandle {
  streamSeq: number
  chunk: (chunk: unknown) => void
  end: (reason: TapEndReason) => void
}

type Listener = (event: TapEvent) => void

const listeners = new Set<Listener>()
let nextSeq = 0

function emit(event: TapEvent) {
  for (const listener of listeners) {
    try { listener(event) } catch { /* a preview must never break the stream */ }
  }
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function tapStreamChunk(sessionId: string, chunk: unknown, streamSeq = 0) {
  try { emit({ type: 'chunk', sessionId, chunk, streamSeq }) } catch { /* noop */ }
}

export function tapStreamStart(sessionId: string, meta: TapMeta, signal?: AbortSignal): TapHandle {
  const streamSeq = ++nextSeq
  let ended = false
  const end = (reason: TapEndReason) => {
    if (ended) return
    ended = true
    try { emit({ type: 'end', sessionId, reason, streamSeq }) } catch { /* noop */ }
  }
  try {
    emit({ type: 'start', sessionId, meta, streamSeq })
    if (signal) {
      if (signal.aborted) end('aborted')
      else signal.addEventListener('abort', () => end('aborted'), { once: true })
    }
  } catch { /* noop */ }
  return {
    streamSeq,
    chunk: (chunk: unknown) => tapStreamChunk(sessionId, chunk, streamSeq),
    end,
  }
}
