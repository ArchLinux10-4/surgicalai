import { refreshInBackground, useFolderRefresh } from '../lib/folderFiles'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { useAppStore } from '../stores/appStore'
import { GitApprovalCard, GitLevelPill } from './GitApprovalCard'
import { DockResizeHandle, useCommandDockHeight } from './DockResizeHandle'
import { githubPr, recoveryAction } from '../lib/releaseReview'
import { isOfflineSettings } from '../lib/offlineMode'

function CheckGitHub({ sid, branch, commit }: {sid: string; branch: string; commit: string}) {
  const [busy, setBusy] = useState(false)
  const [report, setReport] = useState('')
  const inFlight = useRef(false)
  async function check() {
    const state = useAppStore.getState()
    if (inFlight.current || state.activeSessions !== sid || !state.settings || isOfflineSettings(state.settings)) return
    inFlight.current = true
    setBusy(true)
    setReport('')
    try {
      const result = await api.git.releaseStatus(sid, branch, commit)
      if (typeof result?.detail !== 'string' || typeof result.ok !== 'boolean') throw new Error()
      setReport(`${result.ok ? 'Remote commit confirmed' : 'Remote commit not confirmed'} · ${result.detail}`)
    } catch {
      setReport('Could not confirm this commit. Check the current branch and GitHub access. Nothing was retried.')
    } finally {
      setBusy(false)
      inFlight.current = false
    }
  }
  return <>
    <button type="button" disabled={busy} onClick={check} className="rounded border border-white/15 px-2 py-1 text-[#e6edf3] disabled:opacity-60">
      {busy ? 'Checking…' : 'Check GitHub again'}
    </button>
    <span role="status" className="w-full whitespace-pre-wrap break-words text-[#b8c3ce]">{report || 'Read-only · no push or PR retry'}</span>
  </>
}

export function refreshRepoBranch(sessionId: string) {
  const state = useAppStore.getState()
  const repoId = state.sessions.find(s => s.id === sessionId)?.repository_id
  if (!repoId) return
  refreshInBackground(sessionId)
  api.repositories.status(repoId).then((st) => {
    const cur = useAppStore.getState()
    cur.setRepositories(cur.repositories.map(r => (
      r.id === repoId ? { ...r, branch: st.branch, dirty: st.dirty } : r
    )))
  }).catch(() => {})
}

export function GitTerminalDock({ compact = false }: { compact?: boolean }) {
  const activeSessions = useAppStore(s => s.activeSessions)
  const online = useAppStore(s => !!s.settings && !isOfflineSettings(s.settings))
  useFolderRefresh(activeSessions)
  const lines = useAppStore(s => s.gitTerminalLines)
  const gitSteps = useAppStore(s => s.gitSteps)
  const gitResult = useAppStore(s => s.gitResult)
  const gitApproval = useAppStore(s => s.gitApproval)
  const setGitApproval = useAppStore(s => s.setGitApproval)
  const visible = lines.filter(l => !activeSessions || l.sessionId === activeSessions)
  const steps = gitSteps.filter(step => !activeSessions || step.sessionId === activeSessions)
  const result = gitResult && gitResult.sessionId === activeSessions ? gitResult : null
  const recovery = result && !result.ok ? recoveryAction(result.branch, result.commit) : null
  const approval = gitApproval && (!activeSessions || gitApproval.sessionId === activeSessions)
    ? gitApproval
    : null
  const [open, setOpen] = useState(true)
  const latest = visible[visible.length - 1]
  const bodyRef = useRef<HTMLDivElement>(null)
  const size = useCommandDockHeight(compact)

  useEffect(() => {
    if (approval || visible.length || steps.length || result) setOpen(true)
  }, [approval, visible.length, steps.length, result])

  if (!approval && !latest && !steps.length && !result) return null

  return (
    <div className="border-t border-white/10 bg-[#0c1014]">
      {open && (steps.length > 0 || result || latest) && (
        <DockResizeHandle
          targetRef={bodyRef}
          targetId="git-dock-output"
          height={size.height}
          max={size.max}
          compact={compact}
          label="Resize Git command output"
          onResize={size.setHeight}
          onReset={size.reset}
        />
      )}
      <button
        type="button"
        className="flex w-full items-center gap-2 px-3 py-1 text-left text-[11px] text-[#9aa4ae]"
        onClick={() => setOpen(v => !v)}
      >
        <span>{open ? '▾' : '▸'}</span>
        <span className="font-semibold text-[#e6edf3]">Git</span>
        {latest && <GitLevelPill level={latest.level} />}
        {latest && (
          <span className="truncate font-mono text-[11px] text-[#d6d6d6]">
            {latest.command} {latest.exit_code === 0 ? '' : `(exit ${latest.exit_code})`}
          </span>
        )}
      </button>
      {open && (steps.length > 0 || result || latest) && (
        <div ref={bodyRef} id="git-dock-output" style={size.style} className="min-h-0 overflow-auto">
        {steps.length > 0 && (
          <ul className="space-y-0.5 px-3 pb-2 text-[11px]">
            {steps.map((step, i) => (
              <li key={`${step.name}-${i}`} className={step.ok ? 'text-success' : 'text-danger'}>
                {step.ok ? '✓' : '✗'} {step.name}. {step.detail.split('\n')[0]}
              </li>
            ))}
          </ul>
        )}
        {result && (
          <div className="flex flex-wrap items-center gap-2 px-3 pb-2 text-[11px]">
            <span className={result.ok ? 'text-success' : 'text-danger'}>
              {result.ok
                ? (githubPr(result.pr_url) || result.verified.length ? 'Verified on GitHub' : 'Git finished')
                : 'Git did not finish'}
              {result.branch ? ` · ${result.branch}` : ''}
              {result.commit ? ` · ${result.commit.slice(0, 7)}` : ''}
            </span>
            {githubPr(result.pr_url) && (
              <a className="text-accent underline" href={result.pr_url} target="_blank" rel="noreferrer">
                Open pull request
              </a>
            )}
            {result.fix_url && !result.ok && (
              <a className="text-[#ff9900] underline" href={result.fix_url} target="_blank" rel="noreferrer">
                Fix GitHub access
              </a>
            )}
            {online && recovery === 'check' && <CheckGitHub key={JSON.stringify([result.sessionId, result.branch, result.commit, result.action])} sid={result.sessionId} branch={result.branch} commit={result.commit} />}
            {recovery === 'review' && <span className="text-[#b8c3ce]">Review Git status first. No exact commit to check.</span>}
            {result.next && <span className="w-full whitespace-pre-wrap break-words text-[#9aa4ae]">{result.action === 'publish' ? result.next : result.next.split('\n')[0]}</span>}
          </div>
        )}
        {latest && !steps.length && (
          <pre className="px-3 pb-2 font-mono text-[11px] text-[#c8c8c8] whitespace-pre-wrap">
            {(latest.stdout || latest.stderr || '').slice(0, 32000)}
          </pre>
        )}
        </div>
      )}
      {approval && (
        <GitApprovalCard
          command={approval.command}
          level={approval.level}
          title={approval.title}
          summary={approval.summary}
          onDecide={(action, command) => {
            approval.reply({ action, command })
            setGitApproval(null)
          }}
        />
      )}
    </div>
  )
}
