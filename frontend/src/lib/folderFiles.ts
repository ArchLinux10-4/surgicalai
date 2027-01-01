import { api } from '../api/client'
import { useEffect } from 'react'
import { useAppStore } from '../stores/appStore'
import { toast } from './toast'
import { acquireApplyLock, releaseApplyLock, isApplyLocked, APPLY_LOCK_EVENT } from './fileApplyLock'
import { resolveChangeFile, identityError } from './fileIdentity'
import { reportFolderSync } from './folderSyncState'
import { buildChangeLedger } from './changeLedger'
import type { SessionFile } from '../types'

export function assertActiveFile(sessionId: string, id: string, filename: string) {
  const state = useAppStore.getState()
  if (state.activeSessions !== sessionId || !resolveChangeFile(state.sessionFiles, sessionId, filename, {file_id: id})) {
    throw new Error(identityError)
  }
}

// The app has one active file list. A slow response from a prior session,
// branch, or upload must never replace a more recent snapshot.
let generation = 0
const reading = new Map<string, number>()
export async function refreshFiles(sessionId: string) {
  const initial = useAppStore.getState()
  if (!sessionId || initial.activeSessions !== sessionId) return
  const request = ++generation
  reading.set(sessionId, request)
  let files: SessionFile[]
  try { files = await api.sessionFiles.list(sessionId) }
  finally { if (reading.get(sessionId) === request) reading.delete(sessionId) }
  const current = useAppStore.getState()
  if (request === generation && current.activeSessions === sessionId && current.sessionFiles === initial.sessionFiles) {
    current.setSessionFiles(files)
    return files
  }
}

export function refreshInBackground(sessionId: string) {
  void refreshFiles(sessionId).catch(() => {})
}

type State = ReturnType<typeof useAppStore.getState>
function busy(s: State, sid: string) {
  return s.activeSessions !== sid || !!s.settings?.is_hosted || s.isStreaming || !!s.streamingSessions[sid]?.isStreaming ||
    [s.gitApproval, s.localApproval, s.awsApproval, s.mcpApproval].some(a => a?.sessionId === sid)
}

// A single active list can be observed by more than one mounted surface. Only
// one worker per session, one status read after all batches, never one per row.
const running = new Set<string>()
const checked = new WeakSet<SessionFile[]>()

async function reconcile(sid: string, files: SessionFile[]) {
  const state = useAppStore.getState()
  if (document.hidden || state.activeSessions !== sid || state.sessionFiles !== files ||
      state.settings?.is_hosted || checked.has(files) || reading.has(sid) || running.has(sid)) return
  const targets = files.filter(f => f.disk_state === 'outdated' && f.session_id === sid && f.repo_path === f.filename)
  if (!targets.length) { reportFolderSync(sid); return }
  let completed = 0, updated = 0
  const report = (phase: 'syncing' | 'error' | 'done' | 'deferred') => {
    if (useAppStore.getState().activeSessions === sid) reportFolderSync(sid, { phase, completed, updated, total: targets.length })
  }
  if (busy(state, sid)) { report('deferred'); return }
  running.add(sid)
  let attempted = false, failed = false, deferred = false, interrupted = false, serverBusy = false
  const held = new Set<string>()
  const current = () => {
    const s = useAppStore.getState()
    return !document.hidden && !busy(s, sid) && s.sessionFiles === files && s.messages === state.messages
  }
  try {
    report('syncing')
    // Protect live cards not yet persisted. The server independently checks
    // stored proposals, including when history is still loading on this device.
    if (state.messages.some(m => m.surgical_data)) {
      const { applied_ids, resolved } = await api.surgical.getApplied(sid)
      const ledger = buildChangeLedger({
        messages: state.messages, appliedIds: new Set(applied_ids),
        resolvedIds: new Set((resolved || []).map(r => r.id)), sessionId: sid, sessionFiles: files,
      })
      for (const f of ledger.files) if (f.clean.length || f.flagged.length) held.add(f.filename)
    }
    const prefix = `sai-skipped:${sid}:`
    let skipped: string[] = []
    try { skipped = Object.keys(localStorage).filter(k => k.startsWith(prefix) && localStorage.getItem(k) === '1').map(k => k.slice(prefix.length)) } catch { /* keep server-side review guard */ }
    for (let start = 0; start < targets.length; start += 100) {
      if (!current()) { interrupted = true; break }
      const batch = targets.slice(start, start + 100)
      const revisions: Record<string, string> = {}
      try {
        for (const f of batch) {
          if (!f.disk_revision) { failed = true; continue }
          if (held.has(f.filename) || !acquireApplyLock(f.id)) { deferred = true; continue }
          revisions[f.id] = f.disk_revision
        }
        if (Object.keys(revisions).length) {
          attempted = true
          const result = await api.sessionFiles.reconcileFolder(sid, revisions, skipped)
          updated += result.updated.length
          if (result.held.length) deferred = true
          if (result.busy) { serverBusy = deferred = true; break }
        }
        completed += batch.length
        report('syncing')
      } finally { Object.keys(revisions).forEach(releaseApplyLock) }
    }
  } catch { failed = true }
  finally {
    try {
      // The server may have committed a partial batch before disconnecting.
      // Only a fresh list can establish what happened. Never assume success.
      if (attempted && useAppStore.getState().activeSessions === sid) {
        const latest = await refreshFiles(sid)
        if (!latest) interrupted = true
        if (latest && !interrupted) {
          checked.add(latest)
          const waiting = latest.filter(f => f.disk_state === 'outdated')
          if (waiting.length && !deferred) failed = true
          if (!waiting.length) deferred = false
        }
      }
    } catch { failed = true }
    running.delete(sid)
    report(failed ? 'error' : deferred || interrupted ? 'deferred' : 'done')
    const after = useAppStore.getState()
    if (serverBusy && !failed && !busy(after, sid)) {
      // Another client may own the run. Probe only this session and only
      // while this same deferred snapshot is still visible.
      window.setTimeout(() => {
        const s = useAppStore.getState()
        if (!document.hidden && !busy(s, sid) && s.sessionFiles === after.sessionFiles) refreshInBackground(sid)
      }, 5000)
    } else if (after.activeSessions === sid && after.sessionFiles !== files && !checked.has(after.sessionFiles)) {
      void reconcile(sid, after.sessionFiles)
    }
  }
}

// The mobile Files tab replaces the chat (and its terminal dock) entirely.
export function useFolderRefresh(sessionId: string | null, onMount = false) {
  const files = useAppStore(s => s.sessionFiles)
  const paused = useAppStore(s => !sessionId || busy(s, sessionId))
  useEffect(() => {
    if (!sessionId) return
    // Coalesce initial lists, uploads, and back-to-back Git results.
    const timer = window.setTimeout(() => { void reconcile(sessionId, files) }, 90)
    return () => window.clearTimeout(timer)
  }, [sessionId, files, paused])
  useEffect(() => {
    if (!sessionId) return
    let timer = 0
    const refresh = () => {
      const state = useAppStore.getState()
      if (document.hidden || state.activeSessions !== sessionId) return
      if (state.sessions.some(s => s.id === sessionId && s.repository_id) || state.sessionFiles.some(f => f.repo_path || f.outside_path)) {
        window.clearTimeout(timer)
        timer = window.setTimeout(() => {
          void refreshFiles(sessionId).catch(() => {
            if (useAppStore.getState().activeSessions === sessionId) {
              reportFolderSync(sessionId, { phase: 'error', completed: 0, total: 0, updated: 0 })
            }
          })
        }, 60)
      }
    }
    if (onMount) refresh()
    const retryHeld = (event: Event) => {
      if (running.has(sessionId) || (event as CustomEvent).detail?.locked) return
      if (useAppStore.getState().sessionFiles.some(f => f.disk_state === 'outdated' && !isApplyLocked(f.id))) refresh()
    }
    const unsubscribe = useAppStore.subscribe((s, prev) => {
      if ((s.sidebarTab === 'files' && prev.sidebarTab !== 'files') || (busy(prev, sessionId) && !busy(s, sessionId))) refresh()
    })
    window.addEventListener(APPLY_LOCK_EVENT, retryHeld)
    window.addEventListener('sai-applied-refresh', retryHeld)
    window.addEventListener('sai-refresh-folder', refresh)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      unsubscribe()
      window.clearTimeout(timer)
      window.removeEventListener(APPLY_LOCK_EVENT, retryHeld)
      window.removeEventListener('sai-applied-refresh', retryHeld)
      window.removeEventListener('sai-refresh-folder', refresh)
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
