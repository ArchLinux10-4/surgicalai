import { useState } from 'react'
import { openBrowserTo } from '../browser/openBrowser'
import {
  commandLine,
  diskNotice,
  statusLine,
  unsavedCopy,
} from '../lib/projectPreview'
import { useProjectPreview } from '../lib/useProjectPreview'

/** Compact strip under a Sandpack preview. All feedback is inline. */
export function ProjectPreviewBar({
  sessionId,
  fileId,
  emphasized,
  previewIsUnsaved,
}: {
  sessionId?: string
  fileId?: string
  emphasized: boolean
  previewIsUnsaved: boolean
}) {
  const { status, localError, run, stop, save } = useProjectPreview({
    eligible: true,
    sessionId,
    fileId,
  })
  const [showLog, setShowLog] = useState(false)
  if (!status) return null

  const notice = diskNotice(status.disk_state, previewIsUnsaved)
  const line = statusLine(status)
  const unsaved = status.state === 'running' || status.state === 'installing' || status.state === 'starting' || status.state === 'failed'
    ? unsavedCopy(status.unsaved_total || 0, !!status.auto_apply)
    : null
  const buttonCls = emphasized
    ? 'px-2 py-0.5 rounded-md bg-accent text-white text-[11px] font-semibold hover:bg-accent/90'
    : 'px-2 py-0.5 rounded-md border border-border text-[11px] font-medium text-ink hover:bg-overlay'

  return (
    <div className="px-3 py-1.5 border-b border-border bg-surface/80 text-[11px] text-muted space-y-1">
      {!status.available && (
        <p className="text-muted">{status.message}</p>
      )}
      {status.available && status.state === 'idle' && (
        <div className="flex items-center gap-2 min-w-0">
          <button type="button" className={buttonCls} onClick={() => { void run(false) }}>
            Run dev server
          </button>
          <span className="truncate" title={commandLine(status)}>{commandLine(status) || 'Dev server on this Mac'}</span>
        </div>
      )}
      {status.available && (status.state === 'installing' || status.state === 'starting') && (
        <div className="flex items-center gap-2">
          <span className="text-ink">{line}</span>
          <button type="button" className="text-muted hover:text-ink" onClick={() => { void stop() }}>Stop</button>
        </div>
      )}
      {status.available && status.state === 'running' && (
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-ink truncate">{status.url}</span>
          <button type="button" className={buttonCls} onClick={() => openBrowserTo(status.url || '', sessionId || null)}>Open in Browser</button>
          <button type="button" className="text-muted hover:text-ink" onClick={() => { void stop() }}>Stop</button>
        </div>
      )}
      {status.available && status.state === 'stopped' && (
        <div className="flex items-center gap-2">
          <span>Dev server stopped.</span>
          <button type="button" className={buttonCls} onClick={() => { void run(false) }}>Run dev server</button>
        </div>
      )}
      {status.available && status.state === 'failed' && (
        <div className="space-y-1">
          <p className="text-red-400">{status.message || 'The dev server failed.'}</p>
          <div className="flex items-center gap-2">
            <button type="button" className={buttonCls} onClick={() => { void run(false) }}>Retry</button>
            {status.log_tail && (
              <button type="button" className="text-muted hover:text-ink" onClick={() => setShowLog((v) => !v)}>
                {showLog ? 'Hide log' : 'Show log'}
              </button>
            )}
          </div>
          {showLog && status.log_tail && (
            <pre className="max-h-28 overflow-auto whitespace-pre-wrap font-mono text-[10px] text-red-300/80">{status.log_tail}</pre>
          )}
        </div>
      )}
      {notice && <p>{notice}</p>}
      {unsaved && (status.unsaved_total || 0) > 0 && (
        <div className="flex items-center gap-2">
          <span>{unsaved}</span>
          <button type="button" className="font-semibold text-accent hover:underline" onClick={() => { void save() }}>
            Save {status.unsaved_total} to folder
          </button>
        </div>
      )}
      {unsaved && status.auto_apply && (status.unsaved_total || 0) === 0 && <p>{unsaved}</p>}
      {localError && <p className="text-red-400">{localError}</p>}
    </div>
  )
}
