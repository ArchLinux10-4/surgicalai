/** Pub/sub for the changes_request approval card. */

export type ChangeApprovalCard = {
  action: 'apply' | 'save' | 'undo'
  title: string
  items: { id: string; file: string; label: string; request: string; status: string; reason: string; checked: boolean }[]
  diffs: { id: string; file: string; diff: string }[]
  note?: string
  save_to_folder?: boolean
}

export type ChangeApprovalEvent = {
  sessionId: string
  card: ChangeApprovalCard
  reply: (resp: { action: 'approve' | 'reject'; ids: string[] }) => boolean
}

type Listener = (ev: ChangeApprovalEvent) => void

const listeners = new Set<Listener>()

export function subscribeChangeApprovalEvents(listener: Listener): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function publishChangeApprovalEvent(event: ChangeApprovalEvent): void {
  for (const fn of listeners) fn(event)
}
