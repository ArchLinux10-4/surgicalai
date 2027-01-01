import { useEffect, useMemo, useState } from 'react'
import { CheckCircle, ExpandMore } from '@mui/icons-material'
import { api } from '../api/client'
import type { SessionFile } from '../types'
import { migrateLocalApplied } from '../lib/diffChange'
import { refreshFiles } from '../lib/folderFiles'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { notifyApplied } from '../hooks/useApplyChange'
import { toast } from '../lib/toast'
import { clientLog } from '../lib/clientLog'
import { statusLabel, canInclude, summarizeChangeSet, type ProposedChange, type ReviewFile } from '../lib/changeSet'
import { loadChangeSet, useChangeSetStore } from '../stores/changeSetStore'
import { PreviewChangesButton } from './ProposalPreview'
import { FolderFileStatus } from './FolderFileStatus'

type Props = {
  messages: any[]
  sessionId: string
  sessionFiles: SessionFile[]
  setSessionFiles: (files: SessionFile[]) => void
  repoMode: boolean
}

const primary = 'px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-success/15 text-success border border-success/30 hover:bg-success/25 disabled:opacity-40'
const secondary = 'px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-surface text-muted border border-border hover:text-ink disabled:opacity-40'
const link = 'text-[11px] font-semibold text-accent hover:underline disabled:opacity-40'

const baseName = (path: string) => path.split('/').pop() || path
const dismissKey = (sessionId: string) => `sai-bar-dismissed:${sessionId}`

function focusFile(fileId: string) {
  if (fileId) window.dispatchEvent(new CustomEvent('sai-focus-file', { detail: { fileId } }))
}

function Row({ change, children }: { change: ProposedChange; children?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 min-w-0 py-0.5">
      {children}
      <button type="button" className="min-w-0 truncate text-left hover:underline" title={change.file}
        onClick={() => focusFile(change.file_id)}>
        <span className="text-ink">{baseName(change.file)}</span>
        <span className="text-muted"> · {change.symbol || change.summary || 'change'}</span>
      </button>
      <span className="shrink-0 font-mono text-[10px]">
        <span className="text-success">+{change.added}</span> <span className="text-danger">-{change.removed}</span>
      </span>
    </div>
  )
}

export function ChangesStatusBar({ messages, sessionId, sessionFiles, repoMode }: Props) {
  const snapshot = useChangeSetStore(s => s.bySession[sessionId])
  const summary = useMemo(() => summarizeChangeSet(snapshot), [snapshot])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [open, setOpen] = useState<'' | 'ready' | 'left'>('')
  const [unticked, setUnticked] = useState<Set<string>>(new Set())
  const [review, setReview] = useState<ReviewFile[] | null>(null)
  const [dismissed, setDismissed] = useState(() => {
    try { return localStorage.getItem(dismissKey(sessionId)) || '' } catch { return '' }
  })
  const latestCard = messages.filter(m => m.surgical_data).slice(-1)[0]?.id || ''

  useEffect(() => {
    void migrateLocalApplied(sessionId).catch(() => {}).finally(() => loadChangeSet(sessionId))
  }, [sessionId])
  useEffect(() => { void loadChangeSet(sessionId) }, [sessionId, latestCard, sessionFiles])
  useEffect(() => {
    const reload = () => { void loadChangeSet(sessionId) }
    window.addEventListener('sai-applied-refresh', reload)
    return () => window.removeEventListener('sai-applied-refresh', reload)
  }, [sessionId])

  const selected = summary.ready.filter(c => !unticked.has(c.id))
  // A file outside any folder saves too, so Save shows with no folder open.
  const inFolder = repoMode || selected.some(c => {
    const file = sessionFiles.find(f => f.id === c.file_id)
    return !!(file?.repo_path || file?.outside_path)
  })

  /** Every write goes through here so the screen is re-read whether or not it worked. */
  const run = async (label: string, fileIds: string[], action: () => Promise<void>) => {
    if (busy) return
    setError('')
    const locked: string[] = []
    setBusy(label)
    try {
      for (const id of fileIds.filter(Boolean)) {
        if (!acquireApplyLock(id)) throw new Error('A file is already being updated. Please wait.')
        locked.push(id)
      }
      await action()
    } catch (e: any) {
      clientLog('change_bar_action_failed', { action: label, error: String(e?.message || e).slice(0, 200) }, sessionId)
      setError(e?.message || 'That did not work. Nothing else was changed.')
    } finally {
      locked.forEach(releaseApplyLock)
      await refreshFiles(sessionId).catch(() => {})
      notifyApplied()
      await loadChangeSet(sessionId)
      setBusy('')
    }
  }

  const apply = (save: boolean) => run(save ? 'Applying and saving…' : 'Applying…', [...new Set(selected.map(c => c.file_id))], async () => {
    const result = await api.changes.apply(sessionId, {
      ids: selected.map(c => c.id), save_to_folder: save, revision: snapshot?.revision || '',
    })
    const problems = [
      ...result.files.filter(f => !f.ok).map(f => `${f.file}: ${f.error}`),
      ...(result.saved?.conflicts || []).map((c: any) => `${c.filename}: not saved, the folder copy changed.`),
    ]
    clientLog('apply_all_result', { files: result.files.length, failures: problems.length, save }, sessionId)
    setOpen('')
    setUnticked(new Set())
    if (problems.length) throw new Error(problems.join('\n'))
    toast.success(`Applied ${selected.length} change${selected.length === 1 ? '' : 's'}${save ? ' and saved to your folder' : ''}`)
  })

  const openReview = async () => {
    if (review) return setReview(null)
    setError('')
    try {
      setUnticked(new Set())
      setReview((await api.changes.saveReview(sessionId)).files)
    } catch (e: any) {
      setError(e?.message || 'Could not load the review.')
    }
  }

  const save = () => {
    const files = (review || []).filter(f => f.change_ids.some(id => !unticked.has(id)))
    const all = files.flatMap(f => f.change_ids)
    const chosen = all.filter(id => !unticked.has(id))
    return run('Saving…', files.map(f => f.file_id), async () => {
      const result = await api.changes.save(sessionId, {
        file_ids: files.map(f => f.file_id), only_ids: chosen.length === all.length ? null : chosen,
      })
      setReview(null)
      setUnticked(new Set())
      if (result.conflicts.length) throw new Error(result.conflicts.map((c: any) => `${c.filename}: ${c.reason}`).join('\n'))
      toast.success(`Saved ${result.applied.length} file${result.applied.length === 1 ? '' : 's'} to your folder`)
    })
  }

  const undo = () => summary.receipt && run('Undoing…', [], async () => {
    const result = await api.changes.undo(sessionId, summary.receipt!.id)
    const problems = result.files.filter(f => !f.ok).map(f => `${f.file}: ${f.error}`)
    if (problems.length) throw new Error(problems.join('\n'))
    toast.success('Undone')
  })

  const change = (label: string, action: () => Promise<unknown>) => run(label, [], async () => { await action() })

  const toggle = (id: string) => setUnticked(prev => {
    const next = new Set(prev)
    if (!next.delete(id)) next.add(id)
    return next
  })

  const dismiss = () => {
    const key = `${summary.receipt?.id || ''}:${summary.leftOut.map(c => c.id).join(',')}`
    setDismissed(key)
    try { localStorage.setItem(dismissKey(sessionId), key) } catch { /* private mode */ }
  }
  const quietKey = `${summary.receipt?.id || ''}:${summary.leftOut.map(c => c.id).join(',')}`
  // Ready and unsaved work can never be hidden. Notes about the rest can.
  const actionable = summary.ready.length > 0 || summary.unsaved.length > 0
  const visible = actionable || ((summary.open || !!summary.receipt) && dismissed !== quietKey)

  if (!snapshot || (!visible && !error)) return null

  const byId = new Map(snapshot.changes.map(c => [c.id, c]))
  const savable = summary.unsaved.filter(u => u.state === 'pending')
  const conflicted = summary.unsaved
    .filter(u => u.state !== 'pending')
    .map(u => sessionFiles.find(f => f.id === u.file_id))
    .filter((f): f is SessionFile => !!f)

  return (
    <div className="flex flex-col gap-1.5 min-w-0" data-changes-bar="1">
      {error && <p role="alert" className="text-xs text-danger whitespace-pre-line [overflow-wrap:anywhere]">{error}</p>}
      {visible && (
        <div className="rounded-xl border border-border bg-surface/80 text-[12px] divide-y divide-border/60 max-h-[45vh] overflow-y-auto">
          {summary.ready.length > 0 && (
            <div className="px-3.5 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" className="flex items-center gap-1 text-left text-ink font-semibold"
                  aria-expanded={open === 'ready'} onClick={() => setOpen(open === 'ready' ? '' : 'ready')}>
                  <ExpandMore sx={{ fontSize: 16 }} className={open === 'ready' ? '' : '-rotate-90'} />
                  Ready to apply: {summary.ready.length} change{summary.ready.length === 1 ? '' : 's'} in {summary.readyFiles} file{summary.readyFiles === 1 ? '' : 's'}
                  {summary.groups.length > 1 && <span className="font-normal text-muted">· from {summary.groups.length} requests</span>}
                </button>
                <div className="ml-auto flex flex-wrap items-center gap-1.5">
                  <PreviewChangesButton sessionId={sessionId} />
                  <button type="button" className={inFolder ? secondary : primary} disabled={!!busy || !selected.length}
                    onClick={() => void apply(false)}>
                    {busy || (unticked.size ? `Apply ${selected.length}` : 'Apply')}
                  </button>
                  {inFolder && (
                    <button type="button" className={primary} disabled={!!busy || !selected.length} onClick={() => void apply(true)}>
                      Apply and save
                    </button>
                  )}
                </div>
              </div>
              {open === 'ready' && summary.groups.map(group => (
                <div key={group.request} className="mt-1.5">
                  <p className="text-[11px] text-muted truncate" title={group.label}>You asked: {group.label}</p>
                  {group.changes.map(c => (
                    <div key={c.id} className="flex items-center gap-2">
                      <Row change={c}>
                        <input type="checkbox" checked={!unticked.has(c.id)} onChange={() => toggle(c.id)}
                          aria-label={`Include ${c.symbol || c.file}`} />
                      </Row>
                      <button type="button" className={`${link} ml-auto shrink-0`} disabled={!!busy}
                        onClick={() => void change('Removing…', () => api.changes.setAside(sessionId, [c.id]))}>
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
              ))}
            </div>
          )}

          {summary.blocked.length > 0 && (
            <div className="px-3.5 py-2 flex flex-wrap items-center gap-2 text-warning">
              <span>{summary.blocked.length} change{summary.blocked.length === 1 ? '' : 's'} flagged by QA, not part of Apply.</span>
              <button type="button" className={`${link} ml-auto`} onClick={() => focusFile(summary.blocked[0].file_id)}>Open</button>
            </div>
          )}

          {summary.unsaved.length > 0 && (
            <div className="px-3.5 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 text-ink [overflow-wrap:anywhere]">
                  Applied, not saved to your folder: {summary.unsaved.map(u => baseName(u.file)).join(', ')}
                </span>
                {savable.length > 0 && (
                  <button type="button" className={`${primary} ml-auto`} disabled={!!busy} onClick={() => void openReview()}>
                    {review ? 'Close review' : 'Review and save'}
                  </button>
                )}
              </div>
              {conflicted.map(file => <FolderFileStatus key={file.id} file={file} disabled={!!busy} />)}
              {review && (
                <div className="mt-2 space-y-2">
                  {review.filter(f => f.state === 'pending').map(f => (
                    <div key={f.file_id}>
                      <p className="font-semibold text-ink [overflow-wrap:anywhere]">{f.file}</p>
                      {f.other_edits && <p className="text-warning">This file also has edits that are not from these changes. Saving includes them.</p>}
                      {f.change_ids.map(id => {
                        const c = byId.get(id)
                        return c ? (
                          <Row key={id} change={c}>
                            <input type="checkbox" checked={!unticked.has(id)} onChange={() => toggle(id)}
                              aria-label={`Save ${c.symbol || c.file}`} />
                          </Row>
                        ) : null
                      })}
                      <pre className="mt-1 max-h-48 overflow-auto rounded-lg border border-border bg-base p-2 text-[11px] leading-4 font-mono">
                        {f.diff.split('\n').map((line, i) => (
                          <div key={i} className={line.startsWith('+') ? 'text-success' : line.startsWith('-') ? 'text-danger' : 'text-muted'}>{line || ' '}</div>
                        ))}
                      </pre>
                    </div>
                  ))}
                  <button type="button" className={primary}
                    disabled={!!busy || !review.some(f => f.change_ids.some(id => !unticked.has(id)))}
                    onClick={() => void save()}>
                    {busy || (unticked.size ? 'Save only the selected changes' : 'Save to folder')}
                  </button>
                </div>
              )}
            </div>
          )}

          {summary.leftOut.length > 0 && (
            <div className="px-3.5 py-1.5">
              <button type="button" className="flex items-center gap-1 text-muted" aria-expanded={open === 'left'}
                onClick={() => setOpen(open === 'left' ? '' : 'left')}>
                <ExpandMore sx={{ fontSize: 16 }} className={open === 'left' ? '' : '-rotate-90'} />
                Not included ({summary.leftOut.length})
              </button>
              {open === 'left' && summary.leftOut.map(c => (
                <div key={c.id} className="py-0.5">
                  <div className="flex items-center gap-2">
                    <Row change={c} />
                    <button type="button" className={`${link} ml-auto shrink-0`} disabled={!!busy}
                      onClick={() => void change(canInclude(c.status) ? 'Including…' : 'Removing…', () => canInclude(c.status)
                        ? api.changes.include(sessionId, [c.id])
                        : api.changes.setAside(sessionId, [c.id]))}>
                      {canInclude(c.status) ? 'Include' : 'Remove'}
                    </button>
                  </div>
                  <p className="text-[11px] text-muted [overflow-wrap:anywhere]">{statusLabel(c.status)}: {c.reason}</p>
                </div>
              ))}
            </div>
          )}

          {(summary.receipt || !actionable) && (
            <div className="px-3.5 py-1.5 flex flex-wrap items-center gap-2">
              {!actionable && !summary.open && (
                <span className="flex items-center gap-1 text-ink">
                  <CheckCircle sx={{ fontSize: 16 }} className="text-success" /> Nothing left to apply or save
                </span>
              )}
              {summary.receipt && (
                <button type="button" className={link} disabled={!!busy} onClick={() => void undo()}
                  title={`Undo the last write to ${summary.receipt.files.join(', ')}`}>
                  Undo last change to {summary.receipt.files.map(baseName).join(', ')}
                </button>
              )}
              {!actionable && (
                <button type="button" className="ml-auto text-[11px] text-muted hover:text-ink" onClick={dismiss}>Dismiss</button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
