import { useEffect } from 'react'
import { Visibility } from '@mui/icons-material'
import { openBrowserTo } from '../browser/openBrowser'
import { proposalLine, sandboxEntry } from '../lib/proposalPreview'
import { useIsMobileViewport } from '../lib/useIsMobileViewport'
import { useAppStore } from '../stores/appStore'
import {
  loadProposalPreview, startProposalPreview, stopProposalPreview, useProposalPreviewStore,
} from '../stores/proposalPreviewStore'
import { LivePreview } from './LivePreview'

/** The preview runs on this Mac, so hosted and phone views do not offer it. */
function useOffered(): boolean {
  const local = useAppStore(s => !!s.settings && !s.settings.is_hosted)
  const mobile = useIsMobileViewport()
  return local && !mobile
}

export function PreviewChangesButton({ sessionId, only, label = 'Preview changes' }: {
  sessionId: string
  only?: string[]
  label?: string
}) {
  const offered = useOffered()
  const starting = useProposalPreviewStore(s => s.bySession[sessionId]?.state === 'starting')
  if (!offered) return null
  return (
    <button
      type="button"
      disabled={starting}
      className="flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] font-semibold text-accent border border-accent/30 disabled:opacity-50"
      title="See these changes running, without applying them"
      onClick={() => { void startProposalPreview(sessionId, only) }}
    >
      <Visibility sx={{ fontSize: 12 }} />
      {label}
    </button>
  )
}

export function ProposalPreviewBanner({ sessionId }: { sessionId: string }) {
  const offered = useOffered()
  const status = useProposalPreviewStore(s => s.bySession[sessionId] || null)

  useEffect(() => {
    if (offered) void loadProposalPreview(sessionId)
  }, [sessionId, offered])

  if (!offered || !status || !proposalLine(status)) return null
  const entry = status.state === 'idle' ? sandboxEntry(status.files) : null
  return (
    <div className="mb-2 rounded-xl border border-accent/30 bg-accent/10 px-3.5 py-2 text-[12px] text-ink" role="status">
      <div className="flex flex-wrap items-center gap-2">
        <span className="[overflow-wrap:anywhere]">{proposalLine(status)}</span>
        {status.url && (
          <button type="button" className="ml-auto font-semibold text-accent" onClick={() => openBrowserTo(status.url || '', sessionId)}>
            Open
          </button>
        )}
        <button
          type="button"
          className={`${status.url ? '' : 'ml-auto '}text-muted hover:text-ink`}
          onClick={() => { void stopProposalPreview(sessionId) }}
        >
          {status.state === 'running' || status.state === 'starting' ? 'Stop' : 'Close'}
        </button>
      </div>
      {status.state === 'failed' && status.log_tail && (
        <pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap font-mono text-[10px] text-muted">{status.log_tail}</pre>
      )}
      {entry && (
        <div className="mt-2">
          <p className="mb-1 text-muted">Showing {entry.filename} in the in-app sandbox instead.</p>
          <LivePreview
            code={entry.content}
            filename={entry.filename}
            sessionId={sessionId}
            fileId={entry.file_id}
            overrides={Object.fromEntries(status.files.filter(f => f !== entry).map(f => [f.filename, f.content]))}
          />
        </div>
      )}
    </div>
  )
}
