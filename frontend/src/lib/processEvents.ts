/** Dependency-free pub/sub for agent process stream events. */

export type ProcessApprovalEvent = {
  kind: 'approval'
  sessionId: string
  command: string
  level: string
  title: string
  summary: string
  cwd: string
  allowAlways?: boolean
  reply: (resp: { action: string; command?: string; always?: boolean }) => void
}

export type ProcessUpdateEvent = {
  kind: 'update'
  sessionId: string
  payload: Record<string, unknown>
}

export type ProcessPubEvent = ProcessApprovalEvent | ProcessUpdateEvent

type Listener = (ev: ProcessPubEvent) => void

const listeners = new Set<Listener>()

export function subscribeProcessEvents(listener: Listener): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function publishProcessEvent(event: ProcessPubEvent): void {
  for (const fn of listeners) fn(event)
}