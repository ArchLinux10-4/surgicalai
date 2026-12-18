import { useLayoutEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { isOfflineSettings } from '../lib/offlineMode'
import { githubPr, persistedRelease, releaseRequest, releaseTargets, reviewTracker, watchRelease } from '../lib/releaseReview'
import { useAppStore } from '../stores/appStore'
import { refreshRepoBranch } from './GitTerminalDock'

type Props = {sid: string}
type Binding = NonNullable<ReturnType<typeof persistedRelease>>
type Review = Binding & {token: string; command: string; detail: string}

function context(sid: string, state: ReturnType<typeof useAppStore.getState>) {
  if (!state.settings || ('git_agent_tools' in state.settings && state.settings.git_agent_tools === false) ||
      isOfflineSettings(state.settings) || state.activeSessions !== sid || state.isStreaming || state.steerQueues[sid]?.length ||
      [state.gitApproval, state.localApproval, state.awsApproval, state.mcpApproval].some(a => a?.sessionId === sid)) return
  const [ask, answer] = state.messages.slice(-2)
  if (!answer?.surgical_data || ask?.role !== 'user' || !releaseRequest(ask.content)) return
  const repoId = state.sessions.find(s => s.id === sid)?.repository_id
  const repo = state.repositories.find(r => r.id === repoId)
  if (!repo?.branch || !repo.is_git || repo.removed || repo.missing || !repo.github_linked) return
  return JSON.stringify([sid, ask.id, answer.id, repo.id, repo.root_path, repo.github_owner, repo.github_repo, repo.branch])
}

// The card is transient. Neither loaded history nor a file refresh is a receipt.
export function ReleaseReview({sid}: Props) {
  const key = useAppStore(s => context(sid, s))
  return key ? <ReviewCard key={key} sid={sid} identity={key} /> : null
}

function ReviewCard({sid, identity}: Props & {identity: string}) {
  const [scope] = useState(() => {
    const state = useAppStore.getState()
    const repo = state.repositories.find(r => r.id === state.sessions.find(s => s.id === sid)?.repository_id)!
    const [ask, answer] = state.messages.slice(-2)
    return { repo, ask, answer, targets: releaseTargets(sid, state.messages, state.sessionFiles) }
  })
  const {repo, ask, answer, targets} = scope
  const source = repo.branch!
  const [branch, setBranch] = useState(repo.default_branch && source !== repo.default_branch && !/^(main|master)$/.test(source) ? source : '')
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [review, setReview] = useState<Review>()
  const [expanded, setExpanded] = useState(false)
  const [ready, setReady] = useState(false)
  const [busy, setBusy] = useState(false)
  const [writing, setWriting] = useState(false)
  const [error, setError] = useState('')
  const verify = useRef<null | (() => Promise<Binding | undefined>)>(null)
  const locked = useRef(false)
  const cancelled = useRef(false)
  useLayoutEffect(() => {
    if (!targets) return
    const tracker = reviewTracker(targets)
    let revision = 0
    let queue = Promise.resolve()
    const stop = watchRelease(sid, receipt => {
      const token = ++revision
      verify.current = null
      setReview(undefined)
      setReady(false)
      queue = queue.then(async () => {
        if (!await tracker.record(receipt) || token !== revision || cancelled.current) return
        verify.current = async () => {
          const [files, status, messages] = await Promise.all([api.sessionFiles.list(sid), api.repositories.status(repo.id), api.chat.getMessages(sid)])
          const now = useAppStore.getState()
          const [request, result] = now.messages.slice(-2)
          if (token !== revision || context(sid, now) !== identity || request.content !== ask.content ||
              result.surgical_data !== answer.surgical_data || status.id !== repo.id || status.missing ||
              status.branch !== source || !tracker.matches(sid, files)) return
          return persistedRelease(sid, ask.content, targets, messages, files)
        }
        setReady(true)
      }).catch(() => { verify.current = null; setReady(false) })
    })
    return () => { ++revision; verify.current = null; stop() }
  }, [sid, identity, scope])

  function dismiss() {
    cancelled.current = true
    verify.current = null
    setReview(undefined)
    setReady(false)
  }

  async function proceed(approval?: Review) {
    const check = verify.current
    if (locked.current || !check || cancelled.current || !branch.trim() || !title.trim()) return
    locked.current = true
    setBusy(true)
    let submitted = false
    try {
      const binding = await check()
      if (verify.current !== check || cancelled.current) return
      if (!binding || (approval && (approval.request_id !== binding.request_id || approval.answer_id !== binding.answer_id))) {
        setError('Request, folder or branch changed. Review the diff before continuing.')
        return
      }
      if (!approval) {
        const response = await api.git.releaseReview(sid, {...binding, branch: branch.trim(), source, title: title.trim(), body})
        if (verify.current !== check || cancelled.current) return
        const {ok, detail, command, token} = response
        if (ok !== true || !token || !command || !detail) {
          setError(detail || 'Could not verify the release scope.')
          return
        }
        setReview({...binding, detail, command, token})
        return
      }
      // Consume the reviewed token once. No further awaits before dispatch.
      verify.current = null
      setReview(undefined)
      setWriting(true)
      submitted = true
      const result = await api.git.releaseConfirm(sid, approval.token)
      const store = useAppStore.getState()
      if (store.activeSessions === sid && !store.isStreaming && !store.gitApproval) {
        store.clearGitRun(sid)
        store.setGitResult({ sessionId: sid, action: 'publish', ok: result.ok === true,
          branch: result.branch || branch.trim(), commit: result.commit || '', pr_url: githubPr(result.pr_url),
          next: result.detail || 'Check Git status before continuing.', verified: [], fix_url: '' })
        refreshRepoBranch(sid)
      }
      dismiss()
    } catch (err) {
      setError(submitted ? 'Release outcome unknown. Check GitHub and local history before trying again.' :
        err instanceof Error ? err.message : 'Could not verify the request and folder.')
    } finally {
      locked.current = false
      setWriting(false)
      setBusy(false)
    }
  }

  if (!ready) return null
  const button = 'rounded bg-accent px-2 py-1 text-white disabled:opacity-50'
  const field = 'block w-full rounded bg-surface border border-border p-1.5 my-1'
  return <section aria-label="Release review" className="max-h-[42dvh] overflow-auto flex-shrink-0 border-t border-border px-3 py-2 text-xs break-words">
    {!expanded ? <><span className="mr-2">Saved to disk</span><button type="button" className={button} onClick={() => setExpanded(true)}>Review release</button></> : <>
      <p className="font-semibold">{repo.github_owner}/{repo.github_repo} · from {source}</p>
      <blockquote className="my-2 whitespace-pre-wrap border-l-2 border-border pl-2">{ask.content}</blockquote>
      <p className="my-1">Applied: {[...targets!.values()].map(t => t.path).join(', ')}</p>
      <p className="my-1">Git publish can include all eligible local changes, including work outside this request. Check every file before approving. No merge or release script will run.</p>
      {error ? <p role="alert" className="text-danger whitespace-pre-wrap">{error}</p> : writing ? <p role="status">Publishing approved changes…</p> : review ? <>
        <p className="whitespace-pre-wrap">{branch.trim()} · {title.trim()}{body && `\n${body}`}</p>
        <pre className="my-2 whitespace-pre-wrap break-all">{review.detail}</pre>
        <code className="block mb-2 whitespace-pre-wrap break-all">{review.command}</code>
        <button type="button" className={button} disabled={busy} onClick={() => void proceed(review)}>{busy ? 'Rechecking…' : 'Approve commit, push & PR'}</button>
      </> : <>
        <label>PR branch<input className={field} value={branch} disabled={busy} onChange={e => setBranch(e.target.value)} /></label>
        <label>Commit message & PR title<input className={field} value={title} disabled={busy} onChange={e => setTitle(e.target.value)} /></label>
        <label>PR body (optional)<textarea className={field} value={body} disabled={busy} onChange={e => setBody(e.target.value)} /></label>
        <button type="button" className={button} disabled={busy || !branch.trim() || !title.trim()} onClick={() => void proceed()}>{busy ? 'Checking…' : 'Preview changes'}</button>
      </>}
    </>}
    {!writing && <button type="button" className="ml-2 px-2 py-1" onClick={dismiss}>Cancel</button>}
  </section>
}
