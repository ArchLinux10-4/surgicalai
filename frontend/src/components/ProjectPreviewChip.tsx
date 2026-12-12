import { useEffect, useState } from 'react'
import { browserApi } from '../browser/browserClient'
import { openBrowserTo } from '../browser/openBrowser'
import { chipModel, commandLine } from '../lib/projectPreview'
import { useIsMobileViewport } from '../lib/useIsMobileViewport'
import { notePreviewRunning, restartPreview, savePreviewFiles, stopPreview } from '../lib/useProjectPreview'
import { useAppStore } from '../stores/appStore'
import { selectProjectPreview, useProjectPreviewStore, watchProjectPreview } from '../stores/projectPreviewStore'
import { useBrowserStore } from '../browser/browserStore'

function reloadBrowser() {
  const state = useBrowserStore.getState()
  if (state.viewMode === 'preview' && state.frameable) {
    state.bumpPreviewFrame()
    return
  }
  browserApi.reload().catch(() => {})
}

/** Composer chip. Visible whenever a dev server job exists for this chat. */
export function ProjectPreviewChip({ sessionId }: { sessionId: string | null }) {
  const settings = useAppStore((s) => s.settings)
  const mobile = useIsMobileViewport()
  const status = useProjectPreviewStore((s) => selectProjectPreview(s.bySession, sessionId))
  const [open, setOpen] = useState(false)
  const [now, setNow] = useState(() => Date.now() / 1000)
  const [error, setError] = useState('')
  const hosted = !settings || !!settings.is_hosted

  useEffect(() => {
    if (!sessionId || hosted || mobile) return
    return watchProjectPreview(sessionId)
  }, [sessionId, hosted, mobile])

  useEffect(() => {
    if (!sessionId) return
    notePreviewRunning(sessionId, status)
  }, [sessionId, status])

  useEffect(() => {
    if (status?.state !== 'running') return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [status?.state])

  if (!sessionId || hosted || mobile) return null
  const model = chipModel(status, now)
  if (!model.visible || !status) return null

  const dot = model.tone === 'ok' ? 'bg-emerald-400'
    : model.tone === 'busy' ? 'bg-amber-400 animate-pulse'
    : model.tone === 'warn' ? 'bg-amber-400'
    : 'bg-red-400'
  const port = model.sublabel

  const act = async (fn: () => Promise<string | null>) => {
    setError('')
    const err = await fn()
    if (err) setError(err)
  }

  return (
    <div className="relative">
      <button
        type="button"
        className="h-8 px-2.5 rounded-lg text-xs font-medium flex items-center gap-1.5 hover:bg-overlay/60"
        onClick={() => setOpen((v) => !v)}
        title="Dev server on this Mac"
      >
        <span className={`w-2 h-2 rounded-full ${dot}`} />
        <span>{model.label}</span>
        {port && <span className="text-muted max-w-[9rem] truncate">{port}</span>}
      </button>
      {open && (
        <div className="absolute bottom-full mb-2 right-0 w-[min(92vw,360px)] rounded-xl border border-border bg-surface shadow-modal z-50 p-3 text-[12px] text-ink space-y-2">
          <p className="text-muted">{commandLine(status) || 'Dev server on this Mac'}</p>
          <div className="flex flex-wrap gap-2">
            {status.url && (
              <button type="button" className="text-accent" onClick={() => openBrowserTo(status.url || '', sessionId)}>Open in Browser</button>
            )}
            <button type="button" className="text-muted hover:text-ink" onClick={reloadBrowser}>Reload</button>
            <button type="button" className="text-muted hover:text-ink" onClick={() => { void act(() => restartPreview(sessionId, undefined, false)) }}>Restart</button>
            <button type="button" className="text-muted hover:text-ink" onClick={() => { void act(() => stopPreview(sessionId)) }}>Stop</button>
          </div>
          {model.warnings.map((warning) => (
            <div key={warning.id} className="flex items-start justify-between gap-2">
              <p className={warning.id === 'failed' ? 'text-red-400' : 'text-muted'}>{warning.text}</p>
              {warning.action === 'save' && (
                <button
                  type="button"
                  className="shrink-0 font-semibold text-accent"
                  onClick={() => { void act(() => savePreviewFiles(sessionId, (status.unsaved_files || []).map((file) => file.id))) }}
                >
                  Save {status.unsaved_total} to folder
                </button>
              )}
              {warning.action === 'reinstall' && (
                <button type="button" className="shrink-0 font-semibold text-accent" onClick={() => { void act(() => restartPreview(sessionId, undefined, true)) }}>
                  Reinstall and restart
                </button>
              )}
              {warning.action === 'restart' && (
                <button type="button" className="shrink-0 font-semibold text-accent" onClick={() => { void act(() => restartPreview(sessionId, undefined, false)) }}>
                  Restart
                </button>
              )}
            </div>
          ))}
          {status.state === 'failed' && status.log_tail && (
            <pre className="max-h-28 overflow-auto whitespace-pre-wrap font-mono text-[10px] text-muted">{status.log_tail}</pre>
          )}
          {error && <p className="text-red-400">{error}</p>}
          <p className="text-[11px] text-faint">{model.lifetime}</p>
        </div>
      )}
    </div>
  )
}
