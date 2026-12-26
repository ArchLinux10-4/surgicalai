import { create } from 'zustand'
import { api } from '../api/client'
import { openBrowserTo } from '../browser/openBrowser'
import { clientLog } from '../lib/clientLog'
import type { ProposalStatus } from '../lib/proposalPreview'

type State = { bySession: Record<string, ProposalStatus | null> }

export const useProposalPreviewStore = create<State>(() => ({ bySession: {} }))

const POLL_MS = 1500
const polling = new Set<string>()

function set(sessionId: string, status: ProposalStatus | null) {
  useProposalPreviewStore.setState(s => ({ bySession: { ...s.bySession, [sessionId]: status } }))
}

/** Follow a starting server, then open the Browser on it once. */
async function follow(sessionId: string) {
  if (polling.has(sessionId)) return
  polling.add(sessionId)
  try {
    while (useProposalPreviewStore.getState().bySession[sessionId]?.state === 'starting') {
      await new Promise(resolve => setTimeout(resolve, POLL_MS))
      const next = await api.previewProposal.status(sessionId)
      if (useProposalPreviewStore.getState().bySession[sessionId]?.state !== 'starting') return
      set(sessionId, next)
      if (next.state === 'running' && next.url) openBrowserTo(next.url, sessionId)
    }
  } catch (err: any) {
    clientLog('proposal_preview_poll_failed', { error: String(err?.message || err).slice(0, 200) }, sessionId)
  } finally {
    polling.delete(sessionId)
  }
}

export async function startProposalPreview(sessionId: string, only: string[] = []) {
  set(sessionId, {
    available: true, reason: null, message: '', state: 'starting', url: null,
    need_confirm: false, startup_files: [], failures: [], files: [], log_tail: '',
  })
  clientLog('proposal_preview_click', { one_card: only.length > 0 }, sessionId)
  try {
    let status = await api.previewProposal.start({ sessionId, only })
    if (status.need_confirm) {
      const ok = window.confirm(`${status.message}\n\n${status.startup_files.join('\n')}\n\nRun the preview?`)
      if (!ok) return set(sessionId, null)
      status = await api.previewProposal.start({ sessionId, only, confirm: true })
    }
    set(sessionId, status)
    // The server was already up: the files are synced, so just show it.
    if (status.state === 'running' && status.url) openBrowserTo(status.url, sessionId)
    void follow(sessionId)
  } catch (err: any) {
    set(sessionId, {
      available: false, reason: 'error', message: err?.message || 'Could not start the preview.', state: 'idle',
      url: null, need_confirm: false, startup_files: [], failures: [], files: [], log_tail: '',
    })
  }
}

export async function stopProposalPreview(sessionId: string) {
  set(sessionId, null)
  try {
    await api.previewProposal.stop(sessionId)
  } catch (err: any) {
    clientLog('proposal_preview_stop_failed', { error: String(err?.message || err).slice(0, 200) }, sessionId)
  }
}

export async function loadProposalPreview(sessionId: string) {
  try {
    const status = await api.previewProposal.status(sessionId)
    if (status.state === 'running' || status.state === 'starting') {
      set(sessionId, status)
      void follow(sessionId)
    } else {
      const shown = useProposalPreviewStore.getState().bySession[sessionId]?.state
      if (shown === 'running') set(sessionId, null)
    }
  } catch { /* hosted installs do not have this route */ }
}
