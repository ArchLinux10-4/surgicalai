/** Dependency-free pub/sub for browser-agent stream events. */
export type BrowserAgentApprovalEvent = {
  kind: 'approval'
  sessionId: string
  host: string
  action: string
  summary: string
  password: boolean
  reply: (resp: { action: 'approve' | 'reject'; always?: boolean }) => void
}

export type BrowserAgentActionEvent = {
  kind: 'action'
  sessionId: string
  action: string
  target: string
  ok: boolean
  url: string
}

export type BrowserAgentEvent = BrowserAgentApprovalEvent | BrowserAgentActionEvent

type Listener = (ev: BrowserAgentEvent) => void

const listeners = new Set<Listener>()

export function subscribeBrowserAgentEvents(listener: Listener): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function publishBrowserAgentEvent(event: BrowserAgentEvent): void {
  for (const fn of listeners) fn(event)
}
