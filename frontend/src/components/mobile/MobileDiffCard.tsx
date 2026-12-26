import { canInclude, isClosed, isDone, statusLabel, type ProposedChange } from '../../lib/changeSet'
import { loadChangeSet, useChangeSetStore } from '../../stores/changeSetStore'
import { acquireApplyLock, releaseApplyLock } from '../../lib/fileApplyLock'
import { FolderFileStatus } from '../FolderFileStatus'
import { identityError, resolveChangeFile, verifyFileRead } from '../../lib/fileIdentity'
import { assertActiveFile, refreshInBackground, refreshFiles } from '../../lib/folderFiles'
/**
 * MobileDiffCard — touch-optimised diff viewer for mobile.
 * Simplified vs desktop InlineDiffCard: no line-level checkboxes,
 * large touch targets, swipeable before/after view, single Apply All tap.
 * Uses same API calls as InlineDiffCard — no new backend needed.
 * Apply state persisted to both localStorage AND backend DB (survives refresh).
 */
import React, { useState, useEffect } from 'react'
import { api, type ResolvedChange } from '../../api/client'
import { toast } from '../../lib/toast'
import { saveBlob } from '../../lib/saveBlob'
import { clientLog } from '../../lib/clientLog'
import { getApplyGate, provenanceEvidence } from '../../lib/qaApplyPolicy'
import { applyChanges as runApply, applyFailureCopy, notifyApplied } from '../../hooks/useApplyChange'
import type { SmartResult, SessionFile } from '../../types'
import { useAppStore } from '../../stores/appStore'
import { applyQaHeal } from '../../api/qaHeal'

const EMPTY_QA_NOTES: Record<string, any> = {}

interface Props {
  result: SmartResult
  sessionId: string
  sessionFiles: SessionFile[]
  setSessionFiles: (f: SessionFile[]) => void
}

// Applied state is stored on the server. Skip stays local.
const saveApplied = (_sid: string, _cid: string) => {}
const loadApplied = (_sid: string, _ids: string[]): Record<string, boolean> => ({})

// ── Mini diff renderer — shows +/- lines with color ──────────────────────────
function DiffPreview({ diff }: { diff: string }) {
  if (!diff) return null
  const lines = diff.split('\n').slice(0, 60) // cap for mobile
  return (
    <div className="overflow-x-auto rounded-lg bg-[#0d0d0d] border border-border/50">
      <pre className="text-[10px] font-mono p-3 leading-5 min-w-0">
        {lines.map((line, i) => {
          const isAdd = line.startsWith('+') && !line.startsWith('+++')
          const isDel = line.startsWith('-') && !line.startsWith('---')
          const isHead = line.startsWith('@@') || line.startsWith('---') || line.startsWith('+++')
          return (
            <div
              key={i}
              className={
                isAdd  ? 'text-emerald-400 bg-emerald-400/5' :
                isDel  ? 'text-red-400 bg-red-400/5'         :
                isHead ? 'text-blue-400/60'                   :
                'text-[#e6edf3]/60'
              }
            >
              {line || ' '}
            </div>
          )
        })}
        {diff.split('\n').length > 60 && (
          <div className="text-[#9aa4ae] mt-1">... {diff.split('\n').length - 60} more lines</div>
        )}
      </pre>
    </div>
  )
}

// ── Single file change card ───────────────────────────────────────────────────
function FileCard({
  filename, fileData, sessionId, onApplied, qaStatus = '',
}: {
  filename: string
  fileData: { filename: string; file_id: string; changes: any[] }
  sessionId: string
  onApplied: () => void
  qaStatus?: string
}) {
  const liveNotes = useAppStore(s => s.qaNotes[sessionId] ?? EMPTY_QA_NOTES)
  const [expanded, setExpanded]     = useState(false)
  const [applying, setApplying]     = useState(false)
  const [failedNotes, setFailedNotes] = useState<string[]>([])
  const [undoing, setUndoing]       = useState(false)
  const [activeChange, setActive]   = useState(0)
  const [confOpen, setConfOpen]     = useState(false)
  // Per-change applied state — keyed by change.id, same as InlineDiffCard
  const [localApplied, setAppliedMap] = useState<Record<string, boolean>>({})
  // Closed on the server without an apply: dismissed, skipped, superseded, already in the file.
  const [localResolved, setResolvedMap] = useState<Record<string, ResolvedChange>>({})
  const snapshot = useChangeSetStore(s => s.bySession[sessionId])
  useEffect(() => { if (!useChangeSetStore.getState().bySession[sessionId]) void loadChangeSet(sessionId) }, [sessionId])
  // LLM-only QA ack (Option A) — machine hard-stops never ack-apply on mobile.
  const [llmAck, setLlmAck] = useState<Record<string, boolean>>({})

  const liveHeals  = useAppStore(s => s.qaHeals?.[sessionId] ?? EMPTY_QA_NOTES)
  const changes    = (fileData.changes || []).map((c: any) => applyQaHeal(c, liveHeals[c?.id]))
  // The result the user is shown: live note first, then what the card carried.
  const qaOf = (c: any) => liveNotes[c?.id] || c?.qa_result
  // A change with no result yet while the review runs is NOT applicable: the
  // reviewer has not read it and the builder may still fix it.
  const gateOf = (c: any) => getApplyGate(qaOf(c), { qaPending: qaStatus === 'pending' })
  const sessionFilesForId = useAppStore(s => s.sessionFiles)
  const folderFile = resolveChangeFile(sessionFilesForId, sessionId, filename, fileData)
  const effectiveFileId = folderFile?.id || ''
  const changeIds  = changes.map((c: any) => c.id).filter(Boolean)
  // What the server says wins over what this device remembers.
  const serverChanges: Record<string, ProposedChange> = Object.fromEntries((snapshot?.changes || []).map(c => [c.id, c]))
  const appliedMap: Record<string, boolean> = { ...localApplied }
  const resolvedMap: Record<string, boolean> = Object.fromEntries(Object.keys(localResolved).map(id => [id, true]))
  for (const id of changeIds) {
    const known = serverChanges[id]
    if (!known) continue
    appliedMap[id] = isDone(known.status)
    resolvedMap[id] = isClosed(known.status)
  }
  const includeChange = (changeId: string) => {
    api.surgical.clearResolution(sessionId, changeId).catch(() => {})
      .then(() => api.changes.include(sessionId, [changeId]))
      .then(() => {
        setResolvedMap(prev => { const next = { ...prev }; delete next[changeId]; return next })
        notifyApplied()
        return loadChangeSet(sessionId)
      })
      .catch(() => toast.error('Could not include that change. Try again.'))
  }
  const allApplied = changeIds.length > 0 && changeIds.every((id: string) => appliedMap[id] || resolvedMap[id])

  const currentChange = changes[activeChange]
  const diff = currentChange?.diff || ''

  // Load applied state from localStorage + backend DB on mount
  useEffect(() => {
    if (!sessionId || !changeIds.length) return
    // 1. localStorage (instant, no network)
    const local = loadApplied(sessionId, changeIds)
    if (Object.keys(local).length > 0) setAppliedMap(prev => ({ ...local, ...prev }))
    // 2. Backend DB (authoritative — survives clearing localStorage, cross-browser)
    api.surgical.getApplied(sessionId)
      .then(({ applied_ids, resolved }) => {
        const fromDB: Record<string, boolean> = {}
        for (const id of applied_ids) {
          if (changeIds.includes(id)) fromDB[id] = true
        }
        if (Object.keys(fromDB).length > 0) {
          // DB overrides localStorage so a later refresh cannot be overwritten by a stale local false
          setAppliedMap(prev => ({ ...prev, ...fromDB }))
        }
        const mine = (resolved || []).filter(r => changeIds.includes(r.id))
        if (mine.length) setResolvedMap(prev => ({ ...prev, ...Object.fromEntries(mine.map(r => [r.id, r])) }))
      })
      .catch(() => {})
  }, [sessionId]) // eslint-disable-line react-hooks/exhaustive-deps

  const handleApply = async () => {
    if (!effectiveFileId || applying || allApplied) return
    setFailedNotes([])
    // Option A: never bulk-apply machine hard-stops; LLM-only only if acked.
    const applyChanges = changes.filter((c: any) => {
      const gate = gateOf(c)
      if (gate.kind === 'pending' || gate.kind === 'hard_stop' || appliedMap[c.id] || resolvedMap[c.id]) return false
      if (gate.kind === 'ack_required') return Boolean(llmAck[c?.id])
      return true
    })
    if (applyChanges.length === 0) {
      if (changes.some((c: any) => gateOf(c).kind === 'pending')) {
        toast.error('Wait for the review to finish before applying.')
        return
      }
      const anyHard = changes.some((c: any) => gateOf(c).kind === 'hard_stop')
      clientLog('mobile_diff_apply_all_qa_blocked', {
        filename,
        changeCount: changes.length,
        hardStop: anyHard,
      }, sessionId)
      toast.error(anyHard
        ? 'Machine-verified QA block — retry on desktop / Retry with QA'
        : 'Acknowledge LLM QA (below) before applying, or review on desktop')
      return
    }
    if (!acquireApplyLock(effectiveFileId)) {
      setFailedNotes(['This file is already being updated.'])
      return
    }
    const started = Date.now()
    clientLog('mobile_diff_apply_started', {
      filename,
      fileId: effectiveFileId,
      changeCount: applyChanges.length,
    }, sessionId)
    setApplying(true)
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const current = await api.sessionFiles.get(sessionId, effectiveFileId)
      verifyFileRead(current, sessionId, effectiveFileId, filename)
      const outcome = await runApply({
        sessionId,
        filename,
        fileId: effectiveFileId,
        changes: applyChanges,
        fileContent: current.content,
        expectedSha: current.content_sha,
        mode: 'all',
        save: true,
        saveLabel: `Applied ${applyChanges.length} change${applyChanges.length !== 1 ? 's' : ''}`,
      })
      const realFailed = outcome.failed.filter(item => item.code !== 'already_applied')
      const failedIds = new Set(realFailed.map(item => item.id))
      const newApplied: Record<string, boolean> = {}
      for (const ch of applyChanges) {
        if (ch?.id && !failedIds.has(ch.id)) {
          saveApplied(sessionId, ch.id)
          api.surgical.markApplied(sessionId, ch.id).catch(() => {})
          newApplied[ch.id] = true
        }
      }
      setAppliedMap(prev => ({ ...prev, ...newApplied }))
      setFailedNotes(realFailed.map(item => item.detail || applyFailureCopy(item.code)))
      const flagged = changes.length - applyChanges.length
      clientLog('mobile_diff_apply_succeeded', {
        filename,
        fileId: effectiveFileId,
        okCount: outcome.appliedIds.length,
        flaggedSkipped: flagged,
        failedCount: realFailed.length,
        elapsedMs: Date.now() - started,
      }, sessionId)
      const dest = outcome.destination === 'disk' ? 'Written to disk' : 'Saved to the session copy'
      toast.success(
        `${dest}. Applied ${outcome.appliedIds.length} change${outcome.appliedIds.length !== 1 ? 's' : ''} to ${filename}` +
        (flagged > 0 ? ` (${flagged} QA-flagged, skipped)` : '') +
        (realFailed.length ? ` (${realFailed.length} failed)` : '')
      )
      notifyApplied()
      onApplied()
    } catch (e: any) {
      const msg = e?.message || 'Apply failed'
      setFailedNotes([msg])
      refreshInBackground(sessionId)
      clientLog('mobile_diff_apply_failed', { filename, fileId: effectiveFileId,
        error: String(msg).slice(0, 240), elapsedMs: Date.now() - started }, sessionId)
    } finally {
      releaseApplyLock(effectiveFileId)
      setApplying(false)
    }
  }

  const handleUndo = async () => {
    if (!effectiveFileId || undoing) return
    setFailedNotes([])
    setUndoing(true)
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const undone = await api.sessionFiles.undo(sessionId, effectiveFileId)
      // Unmark all changes for this file
      for (const ch of changes) {
        if (ch?.id) {
          api.surgical.unmarkApplied(sessionId, ch.id).catch(() => {})
        }
      }
      setAppliedMap({})
      toast.success(
        undone?.disk === 'written'
          ? `Undid ${filename} in the chat and on disk`
          : undone?.disk === 'conflict'
            ? `Undid ${filename} in the chat. The file on disk was left alone.`
            : `Undid changes to ${filename}`
      )
      onApplied()
    } catch (e: any) {
      setFailedNotes([e?.message || 'Undo failed'])
    } finally {
      setUndoing(false)
    }
  }

  return (
    <div className={`rounded-xl border overflow-hidden mb-2 ${
      allApplied ? 'border-emerald-500/30 bg-emerald-500/5' : 'border-border bg-surface/60'
    }`}>
      {/* Header row */}
      <button
        className="w-full flex items-center gap-2 px-3 py-2.5 text-left"
        onClick={() => {
          const next = !expanded
          setExpanded(next)
          clientLog('mobile_diff_file_expanded_toggled', {
            filename,
            expanded: next,
            changeCount: changes.length,
          }, sessionId)
        }}
      >
        <span className="text-[11px] font-mono text-ink/80 [overflow-wrap:anywhere] flex-1 min-w-0">{filename}</span>
        <span className="text-[10px] text-muted/60 flex-shrink-0">{changes.length} change{changes.length !== 1 ? 's' : ''}</span>
        {allApplied && <span className="text-emerald-400 text-[10px]">✓</span>}
        <span className={`text-[11px] transition-transform ${expanded ? 'rotate-90' : ''}`}>▶</span>
      </button>

      {expanded && (
        <div className="px-3 pb-3 border-t border-border/50">
          {/* Change selector if multiple */}
          {changes.length > 1 && (
            <div className="flex gap-1.5 mt-2 mb-2 flex-wrap">
              {changes.map((_: any, i: number) => (
                <button
                  key={i}
                  onClick={() => { setActive(i); setConfOpen(false) }}
                  className={`px-2 py-1 rounded-lg text-[10px] border transition-colors ${
                    i === activeChange
                      ? 'bg-[rgba(74,222,128,0.12)] border-[rgba(74,222,128,0.35)] text-[#4ade80]'
                      : 'bg-surface border-border text-muted/60'
                  }`}
                >
                  {changes[i]?.symbol?.name || `Change ${i + 1}`}
                  {appliedMap[changes[i]?.id] && <span className="ml-1 text-emerald-400">✓</span>}
                </button>
              ))}
            </div>
          )}

          {currentChange && serverChanges[currentChange.id] && serverChanges[currentChange.id].status !== 'ready' && (
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
              <span className="font-semibold text-muted">{statusLabel(serverChanges[currentChange.id].status)}</span>
              <span className="min-w-0 flex-1 text-muted/70">{serverChanges[currentChange.id].reason}</span>
              {canInclude(serverChanges[currentChange.id].status) && (
                <button type="button" onClick={() => includeChange(currentChange.id)}
                  className="px-2 py-1 rounded-lg border border-accent/30 text-accent font-semibold">
                  {serverChanges[currentChange.id].status === 'replaced' ? 'Use this instead' : 'Include'}
                </button>
              )}
            </div>
          )}

          {/* Change description */}
          {currentChange?.description && (
            <p className="text-[11px] text-muted/70 mt-2 mb-2">{currentChange.description}</p>
          )}

          {/* Confidence chip + expandable detail (parity with desktop ConfidenceBadge) */}
          {typeof currentChange?.confidence === 'number' && (() => {
            const score: number = currentChange.confidence
            const label = score >= 8 ? 'High' : score >= 6 ? 'Medium' : 'Low'
            const chipColor =
              score >= 8 ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-400' :
              score >= 6 ? 'bg-amber-500/10 border-amber-500/25 text-amber-400'       :
              'bg-red-500/10 border-red-500/25 text-red-400'
            const meaning = score >= 8
              ? 'High — the editor is confident this change is correct and complete.'
              : score >= 6
                ? 'Medium — the change looks right but a quick review is recommended before applying.'
                : 'Low — review carefully before applying; the editor is not certain this is fully correct.'
            const desc: string = (currentChange?.description || '').trim()
            const notes: string[] = Array.isArray(currentChange?.surgeon_notes)
              ? currentChange.surgeon_notes.filter(Boolean) : []
            return (
              <div className="mb-2">
                <button
                  onClick={() => setConfOpen(o => !o)}
                  className={`w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg border text-[11px] ${chipColor}`}
                >
                  <span>🎯</span>
                  <span className="flex-1 text-left font-medium">Confidence: {label}</span>
                  <span className="font-medium">{score}/10</span>
                  <span className={`transition-transform ${confOpen ? 'rotate-90' : ''}`}>▶</span>
                </button>
                {confOpen && (
                  <div className="mt-1 px-2.5 py-2 rounded-lg border border-border bg-surface/60 max-h-[40vh] overflow-y-auto text-[11px]">
                    <p className="text-muted mb-1.5">{meaning}</p>
                    <p className="text-muted/70 italic mb-2">
                      The editor's self-assessment of how certain it is about this specific edit —
                      separate from the QA score below.
                    </p>
                    {desc && (
                      <div className="mb-2">
                        <span className="font-semibold text-ink block mb-0.5">Why this change</span>
                        <p className="text-muted">{desc}</p>
                      </div>
                    )}
                    {notes.length > 0 && (
                      <div>
                        <span className="font-semibold text-ink block mb-0.5">Editor notes</span>
                        <ul className="space-y-1">
                          {notes.map((n, i) => (
                            <li key={i} className="flex gap-1.5 text-muted"><span>•</span><span>{n}</span></li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {score < 7 && (
                      <p className="text-amber-400 mt-1.5">
                        Below the auto-apply comfort threshold (7/10) — flagged for review.
                      </p>
                    )}
                  </div>
                )}
              </div>
            )
          })()}

          {/* QA badge */}
          {currentChange?.qa_result && (() => {
            const qa = currentChange.qa_result
            const verdict = qa?.verdict
            const score   = qa?.qa_score
            const summary = qa?.summary || ''
            return (
              <div className={`flex items-center gap-2 px-2.5 py-1.5 rounded-lg border mb-2 text-[11px] ${
                verdict === 'safe'    ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-400' :
                verdict === 'warning' ? 'bg-amber-500/10 border-amber-500/25 text-amber-400'       :
                verdict === 'blocked' ? 'bg-red-500/10 border-red-500/25 text-red-400'             :
                'bg-surface border-border text-muted/60'
              }`}>
                <span>{verdict === 'safe' ? '✅' : verdict === 'warning' ? '⚠️' : '🚫'}</span>
                <span className="flex-1">{summary}</span>
                {score && <span className="font-medium">{score}/10</span>}
              </div>
            )
          })()}

          {/* Diff preview */}
          <DiffPreview diff={diff} />
        </div>
      )}

      {!effectiveFileId && <p role="alert" className="px-3 pb-2 text-xs text-danger">{identityError}</p>}
      {folderFile?.disk_state && (folderFile.disk_state !== 'applied' || allApplied) && (
        <div className="px-3 pb-2"><FolderFileStatus file={folderFile} disabled={applying || undoing} /></div>
      )}
      {/* Apply / Undo buttons */}
      <div className="px-3 pb-3 pt-1 flex gap-2">
        {!allApplied || !effectiveFileId ? (
          <button
            onClick={handleApply}
            disabled={!effectiveFileId || applying || (() => {
              const applyable = changes.filter((c: any) => {
                const gate = gateOf(c)
                if (gate.kind === 'pending' || gate.kind === 'hard_stop') return false
                if (gate.kind === 'ack_required') return Boolean(llmAck[c?.id])
                return qaOf(c)?.verdict !== 'blocked'
              })
              return applyable.length === 0
            })()}
            className={`flex-1 py-2.5 rounded-xl text-sm font-semibold transition-all flex items-center justify-center gap-2 ${
              applying
                ? 'bg-[rgba(74,222,128,0.12)] border border-[rgba(74,222,128,0.25)] text-[#4ade80]/60 cursor-wait'
                : 'bg-[rgba(74,222,128,0.12)] border border-[rgba(74,222,128,0.35)] text-[#4ade80] hover:bg-[rgba(74,222,128,0.2)] active:scale-95'
            } disabled:opacity-50 disabled:cursor-not-allowed`}
          >
            {applying ? (
              <>
                <span className="w-3.5 h-3.5 border-2 border-[rgba(74,222,128,0.35)] border-t-orange rounded-full animate-spin" />
                Applying...
              </>
            ) : (
              <>✓ Apply {changes.length > 1 ? `ready changes` : 'Change'}</>
            )}
          </button>
        ) : (
          <>
            <div className="flex-1 py-2.5 rounded-xl text-sm font-semibold text-center text-emerald-400 bg-emerald-500/10 border border-emerald-500/25">
              ✓ Applied
            </div>
            <button
              onClick={handleUndo}
              disabled={!effectiveFileId || applying || undoing}
              className="px-3 py-2.5 rounded-xl text-[12px] font-medium border border-border text-muted/60 hover:text-ink hover:border-border/80 transition-colors active:scale-95 disabled:opacity-50"
            >
              {undoing ? (
                <span className="w-3 h-3 border-2 border-muted/40 border-t-muted rounded-full animate-spin block" />
              ) : (
                'Undo'
              )}
            </button>
          </>
        )}
      </div>
      {failedNotes.length > 0 && (
        <p role="alert" className="mx-3 mb-2 text-[11px] text-warning [overflow-wrap:anywhere]">{failedNotes.join(' ')}</p>
      )}
      {qaStatus === 'pending' && changes.some((c: any) => c?.id && !liveNotes[c.id] && !c.qa_result) && (
        <p className="mx-3 mb-2 text-[11px] text-muted">Checking</p>
      )}
      {qaStatus === 'unfinished' && (
        <p className="mx-3 mb-2 text-[11px] text-warning">QA unfinished</p>
      )}

      {!allApplied && !resolvedMap[currentChange?.id] && qaOf(currentChange)?.verdict === 'blocked' && (() => {
        const gate = gateOf(currentChange)
        const evidence = provenanceEvidence(qaOf(currentChange), 3)
        return (
          <div className={`mx-3 mb-2 px-2.5 py-2 rounded-lg border text-[10px] ${
            gate.kind === 'hard_stop'
              ? 'border-red-500/30 bg-red-500/10 text-red-300'
              : 'border-amber-500/30 bg-amber-500/10 text-amber-200'
          }`}>
            <div className="font-semibold mb-0.5">
              {gate.kind === 'hard_stop' ? 'Machine-verified block' : 'LLM QA only'}
              <span className="font-normal opacity-80"> · {gate.reasons.join(' · ')}</span>
            </div>
            {evidence.map((line, i) => (
              <div key={i} className="font-mono opacity-80 truncate">• {line}</div>
            ))}
            <button
              type="button"
              className="mt-1.5 mr-2 px-2 py-1 rounded border border-white/20 text-[10px] font-semibold"
              onClick={() => {
                const row: ResolvedChange = { id: currentChange.id, state: 'dismissed', by: 'user', reason: '' }
                setResolvedMap(p => ({ ...p, [row.id]: row }))
                clientLog('client_change_dismissed', { filename, changeId: row.id, mobile: true }, sessionId)
                api.surgical.setResolution(sessionId, row.id, 'dismissed').then(() => notifyApplied()).catch(() => {
                  toast.error('Could not save the dismissal. It will come back after a refresh.')
                })
              }}
            >
              Dismiss
            </button>
            {gate.kind === 'hard_stop' ? (
              <p className="mt-1 opacity-80">Use Retry with QA on desktop to regenerate.</p>
            ) : (
              <label className="mt-1.5 flex items-start gap-2 text-ink">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={Boolean(llmAck[currentChange.id])}
                  onChange={(e) => {
                    const next = e.target.checked
                    setLlmAck(p => ({ ...p, [currentChange.id]: next }))
                    clientLog(next ? 'mobile_qa_llm_ack_confirmed' : 'mobile_qa_llm_ack_revoked', {
                      filename,
                      changeId: currentChange.id,
                      sources: gate.sources,
                    }, sessionId)
                  }}
                />
                <span>I reviewed this LLM finding — allow Apply</span>
              </label>
            )}
          </div>
        )
      })()}
    </div>
  )
}

// ── New file card ─────────────────────────────────────────────────────────────
function NewFileMobileCard({ file, sessionId }: { file: any; sessionId: string }) {
  const [expanded, setExpanded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const inChat = useAppStore(s => s.sessionFiles.some(f => f.session_id === sessionId && f.filename === file.filename))

  const handleDownload = () => {
    const name = (file.filename || 'file').split('/').pop() || 'file'
    saveBlob(new Blob([file.content || ''], { type: 'text/plain' }), name)
  }

  const handleAdd = async () => {
    if (inChat || saving || useAppStore.getState().activeSessions !== sessionId) return
    setSaveError('')
    setSaving(true)
    try {
      await api.sessionFiles.upload(sessionId, {
        filename: file.filename,
        content: file.content,
        language: file.language,
        origin: 'created',
      })
      await refreshFiles(sessionId)
    } catch (e: any) {
      setSaveError(e?.message || 'Could not verify this file. Check Files before retrying.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="rounded-xl border border-purple/25 bg-purple/5 mb-2 overflow-hidden">
      <button
        className="w-full flex items-center gap-2 px-3 py-2.5 text-left"
        onClick={() => setExpanded(!expanded)}
      >
        <span className="text-purple text-[11px] font-semibold">+ New</span>
        <span className="text-[11px] font-mono text-ink/80 [overflow-wrap:anywhere] flex-1 min-w-0">{file.filename}</span>
        <span className={`text-[11px] transition-transform ${expanded ? 'rotate-90' : ''}`}>▶</span>
      </button>
      {file.qa_result?.omitted_chars || file.qa_result?.verdict === 'skipped' ? (
        <p role="status" className="px-3 pb-2 text-xs text-amber-600 dark:text-amber-400 break-words">
          {file.qa_result.verdict === 'skipped' ? 'QA unavailable — this file was not reviewed.' : file.qa_result.summary}
        </p>
      ) : null}
      {expanded && (
        <div className="px-3 pb-3 border-t border-border/50">
          {file.summary && <p className="text-[11px] text-muted/70 mt-2 mb-2">{file.summary}</p>}
          <div className="overflow-x-auto rounded-lg bg-[#0d0d0d] border border-border/50 max-h-48 overflow-y-auto">
            <pre className="text-[10px] font-mono p-3 leading-5 text-[#e6edf3]/80">
              {(file.content || '').slice(0, 2000)}
              {(file.content || '').length > 2000 && '\n... (truncated — download to see full file)'}
            </pre>
          </div>
          {saveError && <p role="alert" className="py-2 text-xs text-danger [overflow-wrap:anywhere]">{saveError}</p>}
          <div className="flex items-center gap-2 mt-2.5">
            <button
              onClick={handleAdd}
              disabled={saving || inChat}
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 rounded-lg text-[12px] font-semibold transition-colors ${
                inChat
                  ? 'bg-overlay text-muted border border-border'
                  : 'bg-accent/15 text-accent border border-accent/30 hover:bg-accent/25 disabled:opacity-60'
              }`}
            >
              {inChat ? 'Path already in chat' : saving ? 'Adding…' : '+ Add to session'}
            </button>
            <button
              onClick={handleDownload}
              className="flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-[12px] font-medium bg-overlay text-ink border border-border hover:bg-overlay/80 transition-colors"
            >
              ↓ Download
            </button>
          </div>
          {/* Footer collapse — parity with desktop so the card can be closed from the bottom */}
          <button
            onClick={() => setExpanded(false)}
            className="w-full mt-2 py-1.5 text-[11px] text-muted/70 hover:text-ink flex items-center justify-center gap-1 transition-colors"
          >
            ▲ Collapse
          </button>
        </div>
      )}
    </div>
  )
}

// ── Main export ───────────────────────────────────────────────────────────────
export function MobileDiffCard({ result, sessionId, sessionFiles, setSessionFiles }: Props) {
  const [allApplied, setAllApplied] = useState(false)

  const files      = Object.entries(result.changes_by_file || {})
  const newFiles   = result.new_files || []
  const totalFiles = files.length + newFiles.length

  if (totalFiles === 0) return null

  const handleApplied = async () => {
    refreshInBackground(sessionId)
  }

  return (
    <div className="w-full mt-1">
      {/* Summary header */}
      <div className="flex items-center gap-2 mb-2">
        <span className="text-[11px] font-medium text-ink/60">
          ✂️ {files.length} file{files.length !== 1 ? 's' : ''} changed
          {newFiles.length > 0 && `, ${newFiles.length} new`}
        </span>
      </div>

      {/* File cards */}
      {files.map(([filename, fileData]) => (
        <FileCard
          key={`${sessionId}:${filename}:${fileData.file_id || ""}`}
          filename={filename}
          fileData={fileData as any}
          sessionId={sessionId}
          qaStatus={(result as any).qa_status || ''}
          onApplied={handleApplied}
        />
      ))}

      {/* New file cards */}
      {newFiles.map((f: any) => (
        <NewFileMobileCard key={`${sessionId}:${f.filename}`} file={f} sessionId={sessionId} />
      ))}
    </div>
  )
}
