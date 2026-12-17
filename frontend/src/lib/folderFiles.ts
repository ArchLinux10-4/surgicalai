import { api } from '../api/client'
import { useEffect } from 'react'
import { useAppStore } from '../stores/appStore'
import { toast } from './toast'
import { acquireApplyLock, releaseApplyLock } from './fileApplyLock'
import { resolveChangeFile, identityError } from './fileIdentity'

export function assertActiveFile(sessionId: string, id: string, filename: string) {
  const state = useAppStore.getState()
  if (state.activeSessions !== sessionId || !resolveChangeFile(state.sessionFiles, sessionId, filename, {file_id: id})) {
    throw new Error(identityError)
  }
}

// The app has one active file list. A slow response from a prior session,
// branch, or upload must never replace a more recent snapshot.
let generation = 0
export async function refreshFiles(sessionId: string) {
  const initial = useAppStore.getState()
  if (!sessionId || initial.activeSessions !== sessionId) return
  const request = ++generation
  const files = await api.sessionFiles.list(sessionId)
  const current = useAppStore.getState()
  if (request === generation && current.activeSessions === sessionId && current.sessionFiles === initial.sessionFiles) {
    current.setSessionFiles(files)
  }
}

export function refreshInBackground(sessionId: string) {
  void refreshFiles(sessionId).catch(() => {})
}

// The mobile Files tab replaces the chat (and its terminal dock) entirely.
export function useFolderRefresh(sessionId: string | null, onMount = false) {
  useEffect(() => {
    if (!sessionId) return
    const refresh = () => {
      const state = useAppStore.getState()
      if (document.hidden || state.activeSessions !== sessionId) return
      if (state.sessions.some(s => s.id === sessionId && s.repository_id) || state.sessionFiles.some(f => f.repo_path)) {
        refreshInBackground(sessionId)
      }
    }
    if (onMount) refresh()
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [sessionId, onMount])
}

/** Bulk saves never escalate to overwrite, even if the folder changed in flight. */
export async function saveFolderFiles(sessionId: string, ids: string[], revision?: string) {
  if (!ids.length || useAppStore.getState().activeSessions !== sessionId) throw new Error(identityError)
  const locked: string[] = []
  try {
    const rows = useAppStore.getState().sessionFiles
    const revisions: Record<string, string> = {}
    for (const id of ids) {
      const file = rows.find(f => f.id === id && f.session_id === sessionId)
      if (!file?.disk_revision || !resolveChangeFile(rows, sessionId, file.filename, { file_id: id }) || (revision
        ? ids.length !== 1 || !['conflict', 'missing'].includes(file.disk_state || '') || revision !== file.disk_revision
        : file.disk_state !== 'pending')) {
        throw new Error('The file list changed. Refresh and review before saving.')
      }
      if (!acquireApplyLock(id)) throw new Error('A file is already being updated. Please wait.')
      locked.push(id)
      revisions[id] = file.disk_revision
    }
    try {
      const result = await api.sessionFiles.apply(sessionId, ids, !!revision, revision, revisions)
      const saved = result.applied.length
      const confirmed = new Set([...result.applied, ...result.skipped.filter(f => f.reason === 'applied')].map(f => f.id))
      if (result.conflicts.length || result.skipped.some(f => f.reason !== 'applied') || ids.some(id => !confirmed.has(id))) {
        throw new Error('Some files changed or are unavailable. Check Files before trying again.')
      }
      if (saved && useAppStore.getState().activeSessions === sessionId) {
        toast.success(`Saved ${saved} file${saved === 1 ? '' : 's'} to the folder`)
        window.dispatchEvent(new CustomEvent('sai-applied-refresh'))
      }
    } catch (err) {
      await refreshFiles(sessionId).catch(() => {})
      throw err
    }
    await refreshFiles(sessionId).catch(() => { throw new Error('Could not refresh folder status. Check Files before retrying.') })
  } finally {
    locked.forEach(releaseApplyLock)
  }
}
