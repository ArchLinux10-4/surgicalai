import { splitPendingChanges } from './diffChange.ts'

export type FileLedger = {
  filename: string
  fileId: string
  messageId: string
  clean: any[]
  flagged: any[]
  appliedCount: number
  disk: 'pending' | 'applied' | 'conflict' | 'missing' | null
}

export type LedgerStatus = 'none' | 'review' | 'flagged' | 'unsaved' | 'clean'

export type Ledger = {
  files: FileLedger[]
  cleanChanges: number
  flaggedChanges: number
  unsavedFiles: number
  status: LedgerStatus
}

function diskOf(
  filename: string,
  fileId: string,
  sessionFiles: { id: string; filename: string; disk_state?: string | null }[],
): FileLedger['disk'] {
  const byId = sessionFiles.find((f) => f.id === fileId)
  const row = byId || sessionFiles.find((f) => f.filename === filename)
  if (!row?.disk_state) return null
  const d = row.disk_state
  if (d === 'pending' || d === 'applied' || d === 'conflict' || d === 'missing') return d
  return null
}

export function buildChangeLedger(i: {
  messages: { id: string; message_type?: string; surgical_data?: string }[]
  appliedIds: Set<string>
  sessionId: string
  sessionFiles: { id: string; filename: string; disk_state?: string | null }[]
}): Ledger {
  const pendingMessages = i.messages.filter(
    (m) => (m.message_type === 'natural_result' || m.message_type === 'surgical_result') && m.surgical_data,
  )
  if (!pendingMessages.length) {
    return { files: [], cleanChanges: 0, flaggedChanges: 0, unsavedFiles: 0, status: 'none' }
  }

  const latestByFile = new Map<string, string>()
  for (const msg of pendingMessages) {
    try {
      const parsed = JSON.parse(msg.surgical_data!)
      for (const fileData of Object.values(parsed.changes_by_file || {}) as any[]) {
        const name = fileData?.filename
        if (name) latestByFile.set(name, msg.id)
      }
    } catch { /* noop */ }
  }

  const files: FileLedger[] = []
  let cleanChanges = 0
  let flaggedChanges = 0
  let unsavedFiles = 0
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
      const fileId =
        fd.file_id || i.sessionFiles.find((f) => f.filename === name)?.id || ''
      const { clean, flagged } = splitPendingChanges(fd?.changes || [], i.appliedIds, i.sessionId)
      const allChanges = fd?.changes || []
      const appliedCount = allChanges.filter((c: any) => c?.id && i.appliedIds.has(c.id)).length
      const disk = diskOf(name, fileId, i.sessionFiles)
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
      if (disk === 'pending' || disk === 'conflict' || disk === 'missing') {
        if (clean.length === 0 && flagged.length === 0 && appliedCount > 0) unsavedFiles += 1
        else if (clean.length === 0 && flagged.length === 0) unsavedFiles += 1
      }
    }
  }

  // unsaved: applied to session but disk not matching
  unsavedFiles = files.filter((f) => {
    if (f.clean.length > 0 || f.flagged.length > 0) return false
    if (f.appliedCount === 0 && f.disk !== 'pending') return false
    return f.disk === 'pending' || f.disk === 'conflict' || f.disk === 'missing'
  }).length

  let status: LedgerStatus = 'none'
  if (cleanChanges > 0) status = 'review'
  else if (flaggedChanges > 0) status = 'flagged'
  else if (unsavedFiles > 0) status = 'unsaved'
  else if (files.length > 0) status = 'clean'

  return { files, cleanChanges, flaggedChanges, unsavedFiles, status }
}