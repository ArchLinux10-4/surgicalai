import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { openBrowserTo } from '../browser/openBrowser'
import { clientLog } from '../lib/clientLog'
import {
  mergeStartResult,
  type ProjectPreviewStatus,
} from './projectPreview'
import { useProcessStore } from '../stores/processStore'
import { useAppStore } from '../stores/appStore'
import { pokeProjectPreview, selectProjectPreview, useProjectPreviewStore, watchProjectPreview } from '../stores/projectPreviewStore'

const pendingOpen = new Set<string>()
const openedUrl: Record<string, string> = {}
const clickAt: Record<string, number> = {}
const loggedFail: Record<string, string> = {}

export function markUserStarted(sessionId: string) {
  pendingOpen.add(sessionId)
  delete openedUrl[sessionId]
  clickAt[sessionId] = Date.now()
}

/** Open the Browser once when a run this user started reaches a URL. */
export function notePreviewRunning(sessionId: string, status: ProjectPreviewStatus | null) {
  if (!sessionId || !status || status.state !== 'running' || !status.url) return
  if (!pendingOpen.has(sessionId)) return
  if (openedUrl[sessionId] === status.url) return
  openedUrl[sessionId] = status.url
  pendingOpen.delete(sessionId)
  clientLog('project_preview_ready', { ms: Date.now() - (clickAt[sessionId] || Date.now()) }, sessionId)
  openBrowserTo(status.url, sessionId)
  void useProcessStore.getState().refresh(sessionId)
}

function remember(sessionId: string, status: ProjectPreviewStatus) {
  const prev = useProjectPreviewStore.getState().bySession[sessionId] || null
  const merged = mergeStartResult(prev, status) || status
  useProjectPreviewStore.getState().setStatus(sessionId, merged, 'file')
  // A start/stop changes server state; make sure the shared poller is running to follow it.
  pokeProjectPreview(sessionId)
  if (merged.state === 'failed' && merged.reason) {
    const key = `${merged.reason}:${merged.started_at || ''}`
    if (loggedFail[sessionId] !== key) {
      loggedFail[sessionId] = key
      clientLog('project_preview_failed', { reason: merged.reason }, sessionId)
    }
  }
  notePreviewRunning(sessionId, merged)
}

export function confirmInstall(command: string | null | undefined, projectDir: string | null | undefined, reinstall: boolean): boolean {
  const cmd = command || 'npm install'
  const dir = projectDir || 'this folder'
  const tail = reinstall ? ', then restart the dev server on this Mac?' : ' on this Mac?'
  return window.confirm(`Run ${cmd} in ${dir}${tail}`)
}

export async function savePreviewFiles(sessionId: string, ids: string[]): Promise<string | null> {
  try {
    let result = await api.sessionFiles.apply(sessionId, ids, false)
    if (result.conflicts?.length) {
      const names = result.conflicts.map((item) => item.filename).join(', ')
      const why = result.conflicts[0].reason === 'missing'
        ? 'is missing from the folder'
        : 'changed on disk after this chat loaded it'
      if (!window.confirm(`${names} ${why}. Save anyway and overwrite it? A backup is kept when backups are on.`)) {
        return null
      }
      result = await api.sessionFiles.apply(sessionId, ids, true)
    }
    window.dispatchEvent(new CustomEvent('sai-applied-refresh'))
    const files = await api.sessionFiles.list(sessionId)
    useAppStore.getState().setSessionFiles(files)
    return null
  } catch (err: any) {
    return err?.message || 'Save failed'
  }
}

export async function startPreview(
  sessionId: string,
  fileId: string | undefined,
  reinstall: boolean,
  alreadyConfirmed = false,
): Promise<string | null> {
  markUserStarted(sessionId)
  clientLog('project_preview_click', {}, sessionId)
  try {
    let status = await api.previewProject.start({
      sessionId,
      fileId,
      confirm_install: alreadyConfirmed,
      reinstall,
    })
    if (status.need_confirm && !alreadyConfirmed) {
      const ok = confirmInstall(status.install_command, status.project_dir, reinstall)
      if (!ok) {
        pendingOpen.delete(sessionId)
        remember(sessionId, status)
        return null
      }
      alreadyConfirmed = true
    }
    if (status.need_confirm && alreadyConfirmed) {
      status = await api.previewProject.start({
        sessionId,
        fileId,
        confirm_install: true,
        reinstall,
      })
    }
    remember(sessionId, status)
    void useProcessStore.getState().refresh(sessionId)
    return null
  } catch (err: any) {
    pendingOpen.delete(sessionId)
    return err?.message || 'Could not start the dev server.'
  }
}

export async function stopPreview(sessionId: string): Promise<string | null> {
  pendingOpen.delete(sessionId)
  try {
    const status = await api.previewProject.stop(sessionId)
    remember(sessionId, status)
    void useProcessStore.getState().refresh(sessionId)
    return null
  } catch (err: any) {
    return err?.message || 'Could not stop the dev server.'
  }
}

export async function restartPreview(sessionId: string, fileId: string | undefined, reinstall: boolean): Promise<string | null> {
  const current = useProjectPreviewStore.getState().bySession[sessionId]
  if (reinstall && !confirmInstall(current?.install_command, current?.project_dir, true)) return null
  const stopped = await stopPreview(sessionId)
  if (stopped) return stopped
  return startPreview(sessionId, fileId, reinstall, reinstall)
}

export function useProjectPreview(opts: {
  eligible: boolean
  sessionId?: string
  fileId?: string
}) {
  const status = useProjectPreviewStore((s) => selectProjectPreview(s.bySession, opts.sessionId || null))
  const [localError, setLocalError] = useState('')

  useEffect(() => {
    if (!opts.eligible || !opts.sessionId) return
    let cancelled = false
    api.previewProject.status(opts.sessionId, opts.fileId).then((next) => {
      if (!cancelled) useProjectPreviewStore.getState().setStatus(opts.sessionId!, next, 'file')
    }).catch(() => {})
    return () => { cancelled = true }
  }, [opts.eligible, opts.sessionId, opts.fileId, status?.unsaved_total])

  useEffect(() => {
    if (!opts.eligible || !opts.sessionId) return
    return watchProjectPreview(opts.sessionId)
  }, [opts.eligible, opts.sessionId])

  useEffect(() => {
    if (!opts.sessionId) return
    notePreviewRunning(opts.sessionId, status)
  }, [opts.sessionId, status])

  const run = async (reinstall = false) => {
    if (!opts.sessionId) return
    setLocalError('')
    const err = await startPreview(opts.sessionId, opts.fileId, reinstall)
    if (err) setLocalError(err)
  }
  const stop = async () => {
    if (!opts.sessionId) return
    setLocalError('')
    const err = await stopPreview(opts.sessionId)
    if (err) setLocalError(err)
  }
  const restart = async (reinstall: boolean) => {
    if (!opts.sessionId) return
    setLocalError('')
    const err = await restartPreview(opts.sessionId, opts.fileId, reinstall)
    if (err) setLocalError(err)
  }
  const save = async () => {
    if (!opts.sessionId || !status?.unsaved_files?.length) return
    setLocalError('')
    const err = await savePreviewFiles(opts.sessionId, status.unsaved_files.map((file) => file.id))
    if (err) setLocalError(err)
    else {
      const next = await api.previewProject.status(opts.sessionId, opts.fileId).catch(() => null)
      if (next) useProjectPreviewStore.getState().setStatus(opts.sessionId, next, 'file')
    }
  }

  return { status, localError, run, stop, restart, save }
}
