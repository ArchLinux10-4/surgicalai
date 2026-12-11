import { useAppStore } from '../stores/appStore'
import { useBrowserAgentStore } from '../browser/agentStore'
import { browserAgentApi } from '../browser/agentApi'

/**
 * Approval row and "what the agent is doing" row for the use_browser tool.
 * Mounted beside the other docks so it stays visible while the Browser view replaces the chat.
 */
export function BrowserAgentDock() {
  const activeSessions = useAppStore(s => s.activeSessions)
  const setBrowserOpen = useAppStore(s => s.setBrowserOpen)
  const approval = useBrowserAgentStore(s => s.approval)
  const last = useBrowserAgentStore(s => s.last)
  const setApproval = useBrowserAgentStore(s => s.setApproval)
  const mine = (sid: string) => !activeSessions || sid === activeSessions
  const slot = approval && mine(approval.sessionId) ? approval : null
  const row = last && mine(last.sessionId) ? last : null
  if (!slot && !row) return null
  const decide = (action: 'approve' | 'reject', always = false) => {
    slot?.reply({ action, always })
    setApproval(null)
  }
  const btn = 'shrink-0 rounded border border-white/15 px-2 py-1 text-[11px] font-semibold text-ink hover:bg-white/5'
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-white/10 bg-[#0c1014] px-3 py-1.5 text-[11px]">
      <span className="font-semibold text-ink">Browser</span>
      {slot ? (
        <>
          <span className="truncate text-[#d6d6d6]">
            The agent wants to {slot.summary || slot.action} on{' '}
            <span className="font-mono">{slot.host || 'this page'}</span>
            {slot.password ? ' (password field)' : ''}
          </span>
          <button type="button" className={btn} onClick={() => decide('approve')}>Allow once</button>
          {!slot.password && slot.host && (
            <button type="button" className={btn} onClick={() => decide('approve', true)}>Always allow this site</button>
          )}
          <button type="button" className={btn} onClick={() => decide('reject')}>Reject</button>
        </>
      ) : row ? (
        <>
          <span className="truncate font-mono text-[#d6d6d6]">
            {row.ok ? '' : 'failed: '}{row.action} {row.target}
          </span>
          <button
            type="button"
            className={btn}
            onClick={() => { if (activeSessions) browserAgentApi.stop(activeSessions).catch(() => {}) }}
          >
            Stop
          </button>
        </>
      ) : null}
      <button type="button" className={btn} onClick={() => setBrowserOpen(true)}>Show browser</button>
    </div>
  )
}
