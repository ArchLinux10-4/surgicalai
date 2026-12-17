import { useState } from 'react'
import { api } from '../api/client'
import { assertActiveFile, refreshFiles, saveFolderFiles } from '../lib/folderFiles'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { hasMatchingFolderPath } from '../lib/fileIdentity'
import { toast } from '../lib/toast'
import type { SessionFile } from '../types'

const labels = {
  applied: ['On disk', 'The chat copy matches your folder. This is separate from Git commit status.'],
  pending: ['Chat only', 'This edit has not been written to your folder.'],
  outdated: ['Folder changed', 'No unsaved chat edits. Reload the folder version into this chat without writing to disk.'],
  removed: ['Removed from folder', 'The chat still has a copy. No unsaved chat edits.'],
  conflict: ['Different versions', 'The chat and folder have different changes. Neither copy was replaced.'],
  missing: ['Missing from folder', 'This chat has edits to a file that is no longer in your folder.'],
  unavailable: ['Cannot verify folder', 'Check that the folder and file are accessible.'],
}

export function FolderFileStatus({ file, compact = false, disabled = false }: {
  file: SessionFile; compact?: boolean; disabled?: boolean
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const state = hasMatchingFolderPath(file) ? file.disk_state : 'unavailable'
  if (!state || !labels[state]) return null
  const [label, help] = labels[state]
  const conflict = state === 'conflict' || state === 'missing'
  const action = state === 'outdated' ? 'Reload from folder'
    : state === 'pending' && !compact ? 'Save to folder'
    : conflict && file.disk_revision ? 'Review' : ''
  const handle = async () => {
    if (busy || disabled) return
    setBusy(true)
    setError('')
    try {
      assertActiveFile(file.session_id, file.id, file.filename)
      if (state === 'outdated') {
        if (!acquireApplyLock(file.id)) throw new Error('This file is already being updated.')
        try {
          await api.sessionFiles.reloadFolder(file.session_id, file.id)
          toast.success('Chat updated from folder', file.filename)
        } catch (err) {
          await refreshFiles(file.session_id).catch(() => {})
          throw err
        } finally {
          releaseApplyLock(file.id)
        }
        await refreshFiles(file.session_id)
      } else {
        if (conflict) {
          const decision = state === 'missing' ? 'Recreate the missing file' : 'Overwrite the current folder version'
          if (!window.confirm(`${file.filename}\n\n${decision} with the chat copy? Only this file will be written. Cancel keeps both versions unchanged.`)) return
        }
        await saveFolderFiles(file.session_id, [file.id], conflict ? file.disk_revision : undefined)
      }
    } catch (err: any) {
      setError(err?.message || 'Check folder status and try again.')
    } finally {
      setBusy(false)
    }
  }
  return <span className="inline-flex min-w-0 max-w-full flex-wrap items-center gap-1.5" title={help}>
    <span className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium ${conflict || state === 'unavailable' ? 'bg-danger/10 text-danger' : 'bg-overlay text-muted'}`}>{label}</span>
    {action && <button type="button" className="text-accent min-h-6 min-w-10 max-sm:min-h-9 text-[11px] font-semibold hover:underline disabled:opacity-50"
      disabled={busy || disabled} onClick={handle} aria-label={`${action}: ${file.filename}`}>
      {busy ? 'Checking…' : action}
    </button>}
    {error && <span role="alert" className="basis-full text-[11px] text-danger [overflow-wrap:anywhere]">{error}</span>}
  </span>
}
