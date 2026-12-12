import { useEffect, useState } from 'react'
import { commandLine, restartCopy, unsavedCopy } from '../lib/projectPreview'
import { restartPreview, savePreviewFiles, stopPreview } from '../lib/useProjectPreview'
import { useAppStore } from '../stores/appStore'
import { selectProjectPreview, useProjectPreviewStore, watchProjectPreview } from '../stores/projectPreviewStore'

/** One row under the Browser address bar while a dev server job exists. */
export function ProjectPreviewBanner() {
  const sessionId = useAppStore((s) => s.activeSessions)
  const settings = useAppStore((s) => s.settings)
  const status = useProjectPreviewStore((s) => selectProjectPreview(s.bySession, sessionId))
  const [error, setError] = useState('')
  const hosted = !settings || !!settings.is_hosted

  useEffect(() => {
    if (!sessionId || hosted) return
    return watchProjectPreview(sessionId)
  }, [sessionId, hosted])

  if (!sessionId || hosted || !status) return null
  if (status.state !== 'installing' && status.state !== 'starting' && status.state !== 'running') return null

  const line = status.state === 'installing'
    ? 'Installing dependencies on this Mac...'
    : status.state === 'starting'
      ? 'Starting the dev server on this Mac...'
      : `Dev server running on this Mac: ${commandLine(status)}`
  const unsaved = unsavedCopy(status.unsaved_total || 0, !!status.auto_apply)
  const hint = restartCopy(status.restart_hint)

  const act = async (fn: () => Promise<string | null>) => {
    setError('')
    const err = await fn()
    if (err) setError(err)
  }

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border bg-surface/90 px-3 py-1 text-[11px] text-muted">
      <span className="font-semibold text-ink">{line}</span>
      <button type="button" className="text-muted hover:text-ink" onClick={() => { void act(() => stopPreview(sessionId)) }}>Stop</button>
      {unsaved && (status.unsaved_total || 0) > 0 && (
        <>
          <span>{unsaved}</span>
          <button type="button" className="font-semibold text-accent" onClick={() => { void act(() => savePreviewFiles(sessionId, status.unsaved_files.map((file) => file.id))) }}>
            Save {status.unsaved_total} to folder
          </button>
        </>
      )}
      {unsaved && status.auto_apply && (status.unsaved_total || 0) === 0 && <span>{unsaved}</span>}
      {hint && (
        <>
          <span>{hint}</span>
          {status.restart_hint === 'deps' && (
            <button type="button" className="font-semibold text-accent" onClick={() => { void act(() => restartPreview(sessionId, undefined, true)) }}>
              Reinstall and restart
            </button>
          )}
        </>
      )}
      {error && <span className="text-red-400">{error}</span>}
    </div>
  )
}
