/** Subscribes once. Imported for its side effect from App.tsx. */
import { useAppStore } from '../stores/appStore.ts'
import { useBuildStore } from './buildStore.ts'
import { subscribe, type TapEvent } from './streamTap.ts'

function applyTap(event: TapEvent) {
  const planTitle = event.type === 'start' && event.meta.kind === 'plan'
    ? useAppStore.getState().plansBySession[event.sessionId]?.title
    : undefined
  const chunk = event.type === 'chunk' && event.chunk && typeof event.chunk === 'object'
    ? event.chunk as Record<string, unknown>
    : undefined
  useBuildStore.getState().apply({
    type: event.type,
    sessionId: event.sessionId,
    now: Date.now(),
    streamSeq: event.streamSeq,
    meta: event.type === 'start' ? event.meta : undefined,
    chunk,
    reason: event.type === 'end' ? event.reason : undefined,
    planTitle,
  })
}

subscribe(applyTap)

if (import.meta.env?.DEV) {
  void import('./dev/replay.ts')
}
