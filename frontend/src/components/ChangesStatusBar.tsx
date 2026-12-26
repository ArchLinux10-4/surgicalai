import { assertActiveFile, refreshFiles, saveFolderFiles } from '../lib/folderFiles'
import { identityError, verifyFileRead } from '../lib/fileIdentity'
import { FolderFileStatus } from './FolderFileStatus'
import { useEffect, useMemo, useState } from 'react'
import { CheckCircle, DoneAll, ExpandMore, FolderOpen } from '@mui/icons-material'
import { api } from '../api/client'
import type { SessionFile } from '../types'
import { buildChangeLedger } from '../lib/changeLedger'
import { migrateLocalApplied } from '../lib/diffChange'
import { PreviewChangesButton } from './ProposalPreview'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { applyChanges as runApply, notifyApplied } from '../hooks/useApplyChange'
import { ApplyProgressStrip } from './ApplyProgressStrip'
import type { ApplyProgress } from '../lib/applyProgress'
import { applyStageLabel } from '../lib/applyProgress'
import { toast } from '../lib/toast'
import { clientLog } from '../lib/clientLog'
import { ApplyAtomicError, summarizeApply, type FileApplyResult } from '../lib/applyOutcome'

type Props = {
  messages: any[]
  sessionId: string
  sessionFiles: SessionFile[]
  setSessionFiles: (files: SessionFile[]) => void
  repoMode: boolean
}

export function ChangesStatusBar({ messages, sessionId, sessionFiles, setSessionFiles, repoMode }: Props) {
  const [appliedIds, setAppliedIds] = useState<Set<string>>(new Set())
  const [resolvedIds, setResolvedIds] = useState<Set<string>>(new Set())
  const [applying, setApplying] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [applyProgress, setApplyProgress] = useState<ApplyProgress | null>(null)
  const [applyStartedAt, setApplyStartedAt] = useState(0)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [dismissedKey, setDismissedKey] = useState('')

  useEffect(() => {
    let current = true
    const fetchApplied = () => {
      migrateLocalApplied(sessionId)
        .catch(() => {})
        .finally(() => {
          api.surgical.getApplied(sessionId)
            .then(({ applied_ids, resolved }: { applied_ids: string[]; resolved?: { id: string }[] }) => {
              if (current) {
                setAppliedIds(new Set(applied_ids))
                setResolvedIds(new Set((resolved || []).map(r => r.id)))
                setLoaded(true)
              }
            })
            .catch(() => { if (current) setLoaded(false) })
        })
    }
    fetchApplied()
    window.addEventListener('sai-applied-refresh', fetchApplied)
    return () => { current = false; window.removeEventListener('sai-applied-refresh', fetchApplied) }
  }, [sessionId])

  const ledger = useMemo(
    () => buildChangeLedger({ messages, appliedIds, resolvedIds, sessionId, sessionFiles }),
    [messages, appliedIds, resolvedIds, sessionId, sessionFiles],
  )

  const latestMsgKey = messages.filter(m => m.surgical_data).slice(-1)[0]?.id || ''
  const showClean = ledger.status === 'clean' && dismissedKey !== latestMsgKey
  const unmatched = ledger.files.some(f => !f.fileId)
  useEffect(() => { setReviewOpen(false) }, [ledger.status])

  if (!loaded) return null
  if (ledger.status === 'none' || (ledger.status === 'clean' && !showClean)) {
    return error ? <p role="alert" className="text-xs text-danger whitespace-pre-line [overflow-wrap:anywhere]">{error}</p> : null
  }

  const focusFile = (fileId: string) => {
    setReviewOpen(false)
    window.dispatchEvent(new CustomEvent('sai-focus-file', { detail: { fileId } }))
  }

  const saveToFolder = async () => {
    if (saving || applying || unmatched) return
    setSaving(true)
    setError('')
    try {
      await saveFolderFiles(sessionId, ledger.pendingIds)
    } catch (e: any) {
      setError(e?.message || 'Save to folder failed')
    } finally {
      setSaving(false)
    }
  }

  const handleApplyAll = async () => {
    if (applying || saving) return
    setError('')
    const started = Date.now()
    setApplying(true)
    setApplyStartedAt(started)
    setApplyProgress({
      stage: 'reading',
      label: applyStageLabel('reading'),
      detail: `Preparing ${ledger.cleanChanges} change${ledger.cleanChanges !== 1 ? 's' : ''}…`,
      fraction: 0,
    })
    let wroteDisk = 0
    let appliedFiles = 0
    let appliedChanges = 0
    let failed = 0
    let failedChanges = 0
    let skippedLocked = 0
    let firstFailReason = ''
    const results: FileApplyResult[] = []
    const markPromises: Promise<any>[] = []
    try {
      // Execute exactly the validated ledger, not a second filename lookup.
      for (const fd of ledger.files) {
          const fdFileId = fd.fileId
          const applyChanges = fd.clean
          if (!applyChanges.length) continue
          assertActiveFile(sessionId, fdFileId, fd.filename)
          if (!acquireApplyLock(fdFileId)) {
            skippedLocked++
            continue
          }
          try {
            const current = await api.sessionFiles.get(sessionId, fdFileId)
            verifyFileRead(current, sessionId, fdFileId, fd.filename)
            const outcome = await runApply({
              sessionId,
              filename: fd.filename,
              fileId: fdFileId,
              changes: applyChanges,
              fileContent: current.content,
              expectedSha: current.content_sha,
              mode: 'all',
            })
            const applied = outcome.raw
            if (outcome.changed) {
              assertActiveFile(sessionId, fdFileId, fd.filename)
              const saved = await api.sessionFiles.update(
                sessionId,
                fdFileId,
                applied.modified_content,
                `Applied ${applyChanges.length} change${applyChanges.length !== 1 ? 's' : ''}`,
                current.content_sha,
                outcome.appliedIds,
              )
              if (saved?.written_to_disk) wroteDisk++
              appliedFiles++
              appliedChanges += applied.applied_count ?? applyChanges.length
            }
            const realFailed = outcome.failed.filter(f => f.code !== 'already_applied')
            failedChanges += realFailed.length
            results.push({
              name: fd.filename,
              applied: outcome.changed ? (applied.applied_count ?? applyChanges.length) : 0,
              failed: realFailed.length,
              error: realFailed[0]?.detail,
              atomic: !!applied?.failed_changes?.some((f: any) => f.atomic_failure),
            })
            for (const id of outcome.appliedIds) {
              markPromises.push(api.surgical.markApplied(sessionId, id).catch((err: any) => {
                clientLog('mark_applied_failed', { change_id: id, error: String(err?.message || err).slice(0, 200) }, sessionId)
              }))
            }
          } catch (e: any) {
            failed++
            const atomic = e instanceof ApplyAtomicError
            results.push({ name: fd.filename, applied: 0, failed: applyChanges.length, error: e?.message || '', atomic })
            if (!firstFailReason) firstFailReason = e?.message || ''
          } finally {
            releaseApplyLock(fdFileId)
          }
      }
      await Promise.all(markPromises)
      await refreshFiles(sessionId)
      notifyApplied()
      const summary = summarizeApply(results)
      clientLog('apply_all_result', {
        severity: summary.severity, files: results.length, applied_files: appliedFiles,
        applied_changes: appliedChanges, failed_files: failed, failed_changes: failedChanges,
        skipped_locked: skippedLocked,
        failures: results.filter(r => r.failed > 0 || r.error).map(r => ({ file: r.name, atomic: !!r.atomic, error: (r.error || '').slice(0, 160) })),
      }, sessionId)
      if (failed === 0 && failedChanges === 0 && !skippedLocked && appliedFiles > 0) {
        const dest = wroteDisk === appliedFiles ? 'Written to disk' : wroteDisk ? `${wroteDisk} written to disk · check Files for the rest` : 'Saved to the session copy'
        toast.success(`${dest}. Applied ${appliedChanges} change(s) across ${appliedFiles} file(s)`)
      } else if (failedChanges > 0 || failed > 0 || skippedLocked) {
        const detail = summary.lines.length ? [summary.title, ...summary.lines].join('\n') : ''
        setError(detail || firstFailReason || (skippedLocked ? 'A file is already being updated. Please wait.' : 'Some changes could not be applied.'))
        if (summary.severity === 'partial') toast.success(`Applied ${appliedChanges} change(s) in ${appliedFiles} file(s). ${results.filter(r => r.failed > 0 || r.error).length} file(s) still need attention.`)
      }
    } catch (e: any) {
      clientLog('apply_all_error', { error: String(e?.message || e).slice(0, 200) }, sessionId)
      setError(e.message || 'Apply all failed')
    } finally {
      setApplying(false)
      setApplyProgress(null)
    }
  }

  return (
    <div className="relative flex flex-col gap-1.5 min-w-0">
      {error && <p role="alert" className="text-xs text-danger [overflow-wrap:anywhere]">{error}</p>}
      {applying && applyProgress && (
        <ApplyProgressStrip progress={applyProgress} startedAt={applyStartedAt} className="max-w-[420px]" />
      )}
      <div className="flex flex-wrap items-center gap-2 px-3.5 py-2 rounded-xl border border-border bg-surface/80 text-[12px]">
        {unmatched ? (
          <span className="text-warning">{identityError}</span>
        ) : ledger.status === 'clean' ? (
          <>
            <CheckCircle sx={{ fontSize: 16 }} className="text-success shrink-0" />
            <span className="text-ink">
              All changes applied · {ledger.files.length} file{ledger.files.length === 1 ? '' : 's'}
            </span>
            <button
              type="button"
              className="ml-auto text-[11px] text-muted hover:text-ink"
              onClick={() => setDismissedKey(latestMsgKey)}
            >
              Dismiss
            </button>
          </>
        ) : (ledger.status === 'attention' || ledger.status === 'outdated') && repoMode ? (
          <>
            <FolderOpen sx={{ fontSize: 16 }} className="text-muted shrink-0" />
            <span className="text-ink">{ledger.status === 'outdated'
              ? 'Folder changed · No chat edits to save for these files'
              : 'Check file differences before writing to the folder'}</span>
            <button type="button" className="ml-auto text-accent font-semibold" aria-expanded={reviewOpen} onClick={() => setReviewOpen(v => !v)}>
              {reviewOpen ? 'Close' : 'Show files'}
            </button>
          </>
        ) : ledger.status === 'unsaved' && repoMode ? (
          <>
            <FolderOpen sx={{ fontSize: 16 }} className="text-accent shrink-0" />
            <span className="text-ink">{ledger.unsavedFiles} file{ledger.unsavedFiles === 1 ? '' : 's'} in chat only</span>
            <button type="button" disabled={saving || applying} className="btn-primary px-2 py-1 text-[11px] ml-auto disabled:opacity-50" onClick={() => { void saveToFolder() }}>
              {saving ? 'Saving…' : 'Save to folder'}
            </button>
          </>
        ) : ledger.status === 'flagged' ? (
          <>
            <span className="text-ink">{ledger.flaggedChanges} QA-flagged change(s) need review</span>
            <button type="button" className="text-accent font-semibold ml-auto" onClick={() => setReviewOpen((v) => !v)}>
              Review
            </button>
          </>
        ) : (
          <>
            <span className="text-ink">
              {ledger.cleanChanges} change{ledger.cleanChanges !== 1 ? 's' : ''} in {ledger.files.filter(f => f.clean.length).length} file(s) to review
            </span>
            <button
              type="button"
              disabled={applying || ledger.cleanChanges === 0}
              className="flex items-center gap-1 px-2 py-1 rounded-lg bg-success/15 text-success border border-success/30 text-[11px] font-semibold disabled:opacity-50"
              onClick={() => { void handleApplyAll() }}
            >
              <DoneAll sx={{ fontSize: 13 }} />
              Apply all
            </button>
            <PreviewChangesButton sessionId={sessionId} label="Preview all pending" />
            <button type="button" className="text-accent font-semibold" onClick={() => setReviewOpen((v) => !v)}>
              Review <ExpandMore sx={{ fontSize: 14 }} style={{ transform: reviewOpen ? 'rotate(180deg)' : undefined }} />
            </button>
          </>
        )}
      </div>
      {reviewOpen && !unmatched && ledger.status !== 'clean' && (
        <ul className="absolute bottom-full left-0 right-0 mb-1 max-h-48 overflow-y-auto rounded-xl border border-border bg-surface shadow-modal z-30 text-[12px]">
          {ledger.files.map((f) => {
            const row = sessionFiles.find(file => file.id === f.fileId)
            if (ledger.status === 'attention' || ledger.status === 'outdated') {
              if (!row?.disk_state || row.disk_state === 'applied') return null
              return <li key={f.filename} className="flex flex-wrap gap-2 items-center justify-between px-3 py-2">
                <span className="font-mono [overflow-wrap:anywhere]">{f.filename}</span>
                <FolderFileStatus file={row} />
              </li>
            }
            return (
            <li key={f.filename}>
              <button
                type="button"
                className="flex w-full flex-col gap-0.5 px-3 py-2 text-left hover:bg-overlay"
                onClick={() => f.fileId && focusFile(f.fileId)}
              >
                <span className="font-mono [overflow-wrap:anywhere]">{f.filename}</span>
                {(f.clean.length > 0 || f.flagged.length > 0 || f.disk === 'pending') && (
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    {f.clean.length > 0 && <span className="text-muted whitespace-nowrap">{f.clean.length} pending</span>}
                    {f.flagged.length > 0 && <span className="text-warning whitespace-nowrap">{f.flagged.length} QA</span>}
                    {f.disk === 'pending' && <span className="text-accent whitespace-nowrap">Not saved</span>}
                  </span>
                )}
              </button>
            </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}