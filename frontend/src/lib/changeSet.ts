/**
 * What the server says about every proposed change, and how the screen groups it.
 * The status bar, the cards and the agent all read the same snapshot.
 */

export type ChangeStatus =
  | 'ready' | 'blocked' | 'applied' | 'saved' | 'in_file' | 'edited'
  | 'replaced' | 'not_included' | 'removed' | 'no_fit' | 'unknown' | 'no_file'

export type ProposedChange = {
  id: string
  kind: 'edit' | 'new'
  message_id: string
  request: number
  request_label: string
  file: string
  file_id: string
  symbol: string
  status: ChangeStatus
  reason: string
  summary: string
  added: number
  removed: number
  qa_score: number | null
}

export type UnsavedFile = { file_id: string; file: string; state: string; change_ids: string[] }
export type ChangeReceipt = { id: string; at: string; by: string; files: string[] }

export type ChangeSnapshot = {
  revision: string
  changes: ProposedChange[]
  unsaved: UnsavedFile[]
  receipts: ChangeReceipt[]
}

export type ReviewFile = UnsavedFile & { diff: string; other_edits: boolean }

const DONE: ChangeStatus[] = ['applied', 'saved', 'in_file', 'edited']
const CLOSED: ChangeStatus[] = ['replaced', 'not_included', 'removed']
/** Shown to the user as left out, each with its reason. Older versions live on their own card. */
const LEFT_OUT: ChangeStatus[] = ['not_included', 'no_fit', 'unknown', 'no_file', 'removed']

export const isDone = (status: ChangeStatus) => DONE.includes(status)
export const isClosed = (status: ChangeStatus) => CLOSED.includes(status)
export const canInclude = (status: ChangeStatus) => CLOSED.includes(status)

const LABELS: Record<ChangeStatus, string> = {
  ready: 'Ready',
  blocked: 'Flagged by QA',
  applied: 'Applied',
  saved: 'Saved',
  in_file: 'Already in your file',
  edited: 'Applied, then edited',
  replaced: 'Replaced',
  not_included: 'Not included',
  removed: 'Removed',
  no_fit: 'No longer fits',
  unknown: 'Check the file',
  no_file: 'File removed',
}

export const statusLabel = (status: ChangeStatus) => LABELS[status] || status

export type RequestGroup = { request: number; label: string; changes: ProposedChange[] }

export function groupByRequest(changes: ProposedChange[]): RequestGroup[] {
  const groups = new Map<number, RequestGroup>()
  for (const change of changes) {
    const group = groups.get(change.request) || { request: change.request, label: change.request_label, changes: [] }
    group.changes.push(change)
    groups.set(change.request, group)
  }
  return [...groups.values()].sort((a, b) => b.request - a.request)
}

export function summarizeChangeSet(snapshot: ChangeSnapshot | undefined) {
  const changes = snapshot?.changes || []
  const ready = changes.filter(c => c.status === 'ready')
  const blocked = changes.filter(c => c.status === 'blocked')
  const leftOut = changes.filter(c => LEFT_OUT.includes(c.status))
  const unsaved = snapshot?.unsaved || []
  const receipt = snapshot?.receipts?.[0]
  return {
    ready,
    readyFiles: new Set(ready.map(c => c.file)).size,
    groups: groupByRequest(ready),
    blocked,
    leftOut,
    unsaved,
    receipt,
    /** Something still needs the user. Changes they removed themselves do not. */
    open: ready.length > 0 || blocked.length > 0 || unsaved.length > 0 || leftOut.some(c => c.status !== 'removed'),
  }
}
