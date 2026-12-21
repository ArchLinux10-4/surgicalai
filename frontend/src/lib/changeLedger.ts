import type { FolderState } from '../types/index.ts'
import { splitPendingChanges } from './diffChange.ts'
import { hasMatchingFolderPath, resolveChangeFile } from './fileIdentity.ts'

export type FileLedger = {
  filename: string
  fileId: string
  messageId: string
  clean: any[]
  flagged: any[]
  appliedCount: number
  disk: FolderState | null
}

export type LedgerStatus = 'none' | 'review' | 'flagged' | 'unsaved' | 'attention' | 'outdated' | 'clean'

export type Ledger = {
  files: FileLedger[]
  cleanChanges: number
  flaggedChanges: number
  unsavedFiles: number
  pendingIds: string[]
  status: LedgerStatus
}

function diskOf(row?: {disk_state?: string | null}): FileLedger['disk'] {
  if (!row?.disk_state) return null
  const d = row.disk_state
  if (d === 'pending' || d === 'applied' || d === 'conflict' || d === 'missing' || d === 'outdated' || d === 'removed' || d === 'unavailable') return d
  return null
}

export function buildChangeLedger(i: {
  messages: { id: string; session_id?: string; message_type?: string; surgical_data?: string }[]
  appliedIds: Set<string>
  /** Ids resolved on the server: skipped, dismissed, superseded or already in the file. */
  resolvedIds?: Set<string>
  sessionId: string
  sessionFiles: { id: string; session_id?: string; filename: string; repo_path?: string | null; disk_state?: string | null }[]
}): Ledger {
  const pendingMessages = i.messages.filter(
    (m) => (!m.session_id || m.session_id === i.sessionId) && (m.message_type === 'natural_result' || m.message_type === 'surgical_result') && m.surgical_data,
  )
  if (!pendingMessages.length) {
    return { files: [], cleanChanges: 0, flaggedChanges: 0, unsavedFiles: 0, pendingIds: [], status: 'none' }
  }

  const latestByFile = new Map<string, string>()
  for (const msg of pendingMessages) {
    try {
      const parsed = JSON.parse(msg.surgical_data!)
      for (const [key, fileData] of Object.entries(parsed.changes_by_file || {}) as [string, any][]) {
        const name = fileData?.filename || key
        if (name) latestByFile.set(name, msg.id)
      }
    } catch { /* noop */ }
  }

  const files: FileLedger[] = []
  let cleanChanges = 0
  let flaggedChanges = 0
  const seenFiles = new Set<string>()

  for (const msg of pendingMessages) {
    let result: any
    try {
      result = JSON.parse(msg.surgical_data!)
    } catch {
      continue
    }
    for (const [fname, fileData] of Object.entries(result.changes_by_file || {})) {
      const fd = fileData as any
      const name = fd?.filename || fname
      if (!name || latestByFile.get(name) !== msg.id || seenFiles.has(name)) continue
      seenFiles.add(name)
      const row = resolveChangeFile(i.sessionFiles, i.sessionId, fname, fd || {})
      const fileId = row?.id || ''
      const { clean, flagged } = splitPendingChanges(fd?.changes || [], i.appliedIds, i.sessionId, i.resolvedIds)
      const allChanges = fd?.changes || []
      const appliedCount = allChanges.filter((c: any) => c?.id && i.appliedIds.has(c.id)).length
      const disk = diskOf(row)
      files.push({
        filename: name,
        fileId,
        messageId: msg.id,
        clean,
        flagged,
        appliedCount,
        disk,
      })
      cleanChanges += clean.length
      flaggedChanges += flagged.length
    }
  }

  // Never expand a bulk save to other files in the session. The Files panel
  // owns those; don't show a green all-clear while they still need attention.
  const pendingIds = files.filter(f => f.disk === 'pending' && f.fileId && !f.clean.length && !f.flagged.length).map(f => f.fileId)
  const unsavedFiles = pendingIds.length
  let status: LedgerStatus = 'none'
  if (cleanChanges > 0) status = 'review'
  else if (flaggedChanges > 0) status = 'flagged'
  else if (files.some(f => !f.fileId)) status = 'attention'
  else if (unsavedFiles > 0) status = 'unsaved'
  else if (files.some(f => f.disk === 'conflict' || f.disk === 'missing' || f.disk === 'unavailable')) status = 'attention'
  else if (files.some(f => f.disk === 'outdated' || f.disk === 'removed')) status = 'outdated'
  else if (files.length > 0 && !i.sessionFiles.some(f => (!f.session_id || f.session_id === i.sessionId) && (!hasMatchingFolderPath(f) || ((f.repo_path || f.disk_state) && f.disk_state !== 'applied')))) status = 'clean'

  return { files, cleanChanges, flaggedChanges, unsavedFiles, pendingIds, status }
}