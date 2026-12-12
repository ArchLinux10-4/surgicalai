import { useEffect, useMemo, useState } from 'react'
import { CheckCircle, DoneAll, ExpandMore, FolderOpen } from '@mui/icons-material'
import { api } from '../api/client'
import type { SessionFile } from '../types'
import { buildChangeLedger } from '../lib/changeLedger'
import { migrateLocalApplied, splitPendingChanges } from '../lib/diffChange'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { applyChanges as runApply, applyFailureCopy, notifyApplied } from '../hooks/useApplyChange'
import { clientLog } from '../lib/clientLog'
import { ApplyProgressStrip } from './ApplyProgressStrip'
import type { ApplyProgress } from '../lib/applyProgress'
import { applyStageLabel } from '../lib/applyProgress'
import { toast } from '../lib/toast'
import type { SmartResult } from '../types'

type Props = {
  messages: any[]
  sessionId: string
  sessionFiles: SessionFile[]
  setSessionFiles: (files: SessionFile[]) => void
  repoMode: boolean
}

export function ChangesStatusBar({ messages, sessionId, sessionFiles, setSessionFiles, repoMode }: Props) {
  const [appliedIds, setAppliedIds] = useState<Set<string>>(new Set())
  const [applying, setApplying] = useState(false)
  const [applyProgress, setApplyProgress] = useState<ApplyProgress | null>(null)
  const [applyStartedAt, setApplyStartedAt] = useState(0)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [dismissedKey, setDismissedKey] = useState('')

  useEffect(() => {
    const fetchApplied = () => {
      migrateLocalApplied(sessionId)
        .catch(() => {})
        .finally(() => {
          api.surgical.getApplied(sessionId)
            .then(({ applied_ids }: { applied_ids: string[] }) => setAppliedIds(new Set(applied_ids)))
            .catch(() => {})
        })
    }
    fetchApplied()
    window.addEventListener('sai-applied-refresh', fetchApplied)
    return () => window.removeEventListener('sai-applied-refresh', fetchApplied)
  }, [sessionId])

  const ledger = useMemo(
    () => buildChangeLedger({ messages, appliedIds, sessionId, sessionFiles }),
    [messages, appliedIds, sessionId, sessionFiles],
  )

  const latestMsgKey = messages.filter(m => m.surgical_data).slice(-1)[0]?.id || ''
  const showClean = ledger.status === 'clean' && dismissedKey !== latestMsgKey

  if (ledger.status === 'none') return null
  if (ledger.status === 'clean' && !showClean) return null

  const focusFile = (fileId: string) => {
    setReviewOpen(false)
    window.dispatchEvent(new CustomEvent('sai-focus-file', { detail: { fileId } }))
  }

  const saveToFolder = async () => {
    try {
      const result = await api.sessionFiles.apply(sessionId, undefined, false)
      if (result.conflicts?.length) {
        if (!window.confirm('Some files changed on disk. Save anyway?')) return
        await api.sessionFiles.apply(sessionId, undefined, true)
      }
      toast.success(`Saved ${result.applied?.length || 0} file(s) to the folder`)
      const fresh = await api.sessionFiles.list(sessionId)
      setSessionFiles(fresh)
      window.dispatchEvent(new CustomEvent('sai-applied-refresh'))
    } catch (e: any) {
      toast.error('Save to folder failed', e?.message)
    }
  }

  const handleApplyAll = async () => {
    const pendingMessages = messages.filter(
      (m) => (m.message_type === 'natural_result' || m.message_type === 'surgical_result') && m.surgical_data,
    )
    const started = Date.now()
    setApplying(true)
    setApplyStartedAt(started)
    setApplyProgress({
      stage: 'reading',
      label: applyStageLabel('reading'),
      detail: `Preparing ${ledger.cleanChanges} change${ledger.cleanChanges !== 1 ? 's' : ''}…`,
      fraction: 0,
    })
    let wroteDisk = false
    let appliedFiles = 0
    let appliedChanges = 0
    let failed = 0
    let failedChanges = 0
    let skippedLocked = 0
    let firstFailReason = ''
    const markPromises: Promise<any>[] = []
    const latestByFile = new Map<string, string>()
    for (const msg of pendingMessages) {
      try {
        const parsed: SmartResult = JSON.parse(msg.surgical_data)
        for (const fname of Object.keys(parsed.changes_by_file || {})) {
          if (fname) latestByFile.set(fname, msg.id)
        }
      } catch {}
    }
    try {
      for (const msg of pendingMessages) {
        let result: SmartResult
        try { result = JSON.parse(msg.surgical_data) } catch { continue }
        for (const [, fileData] of Object.entries(result.changes_by_file || {})) {
          const fd = fileData as any
          if (!fd?.changes?.length) continue
          if (fd.filename && latestByFile.get(fd.filename) !== msg.id) continue
          const fdFileId: string =
            fd.file_id || sessionFiles.find((f) => f.filename === fd.filename)?.id || ''
          if (!fdFileId) {
            failed++
            if (!firstFailReason) firstFailReason = `${fd.filename || 'file'} is not attached to this session`
            continue
          }
          const { clean, flagged } = splitPendingChanges(fd.changes, appliedIds, sessionId)
          const applyChanges = [...clean, ...flagged]
          if (!applyChanges.length) continue
          if (!acquireApplyLock(fdFileId)) {
            skippedLocked++
            continue
          }
          try {
            const current = await api.sessionFiles.get(sessionId, fdFileId)
            const outcome = await runApply({
              sessionId,
              filename: fd.filename,
              fileId: fdFileId,
              changes: applyChanges,
              fileContent: current.content,
              mode: 'all',
            })
            const applied = outcome.raw
            if (applied.modified_content) {
              const saved = await api.sessionFiles.update(
                sessionId,
                fdFileId,
                applied.modified_content,
                `Applied ${applyChanges.length} change${applyChanges.length !== 1 ? 's' : ''}`,
              )
              if (saved?.written_to_disk) wroteDisk = true
              appliedFiles++
              appliedChanges += applied.applied_count ?? applyChanges.length
              const realFailed = (applied.failed_changes || []).filter((f: any) => !f.already_applied)
              failedChanges += realFailed.length
              const failedIds = new Set(realFailed.map((f: any) => f.change_id).filter(Boolean))
              const alreadyAppliedIds = new Set(
                (applied.failed_changes || []).filter((f: any) => f.already_applied).map((f: any) => f.change_id),
              )
              for (const ch of applyChanges) {
                if (ch?.id && (alreadyAppliedIds.has(ch.id) || !failedIds.has(ch.id))) {
                  markPromises.push(api.surgical.markApplied(sessionId, ch.id).catch(() => {}))
                }
              }
            }
          } catch (e: any) {
            failed++
            if (!firstFailReason) firstFailReason = e?.message || ''
          } finally {
            releaseApplyLock(fdFileId)
          }
        }
      }
      const fresh = await api.sessionFiles.list(sessionId)
      setSessionFiles(fresh)
      await Promise.all(markPromises)
      if (failed === 0 && failedChanges === 0 && appliedFiles > 0) {
        const dest = wroteDisk ? 'Written to disk' : 'Saved to the session copy'
        toast.success(`${dest}. Applied ${appliedChanges} change(s) across ${appliedFiles} file(s)`)
        notifyApplied()
      } else if (failedChanges > 0 || failed > 0) {
        toast.error('Some changes could not be applied', firstFailReason?.slice(0, 200))
        notifyApplied()
      }
    } catch (e: any) {
      toast.error(e.message || 'Apply all failed')
    } finally {
      setApplying(false)
      setApplyProgress(null)
    }
  }

  return (
    <div className="relative flex flex-col gap-1.5 min-w-0">
      {applying && applyProgress && (
        <ApplyProgressStrip progress={applyProgress} startedAt={applyStartedAt} className="max-w-[420px]" />
      )}
      <div className="flex flex-wrap items-center gap-2 px-3.5 py-2 rounded-xl border border-border bg-surface/80 text-[12px]">
        {ledger.status === 'clean' ? (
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
        ) : ledger.status === 'unsaved' && repoMode ? (
          <>
            <FolderOpen sx={{ fontSize: 16 }} className="text-accent shrink-0" />
            <span className="text-ink">Applied to chat · {ledger.unsavedFiles} not saved to folder</span>
            <button type="button" className="btn-primary px-2 py-1 text-[11px] ml-auto" onClick={() => { void saveToFolder() }}>
              Save to folder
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
            <button type="button" className="text-accent font-semibold" onClick={() => setReviewOpen((v) => !v)}>
              Review <ExpandMore sx={{ fontSize: 14 }} style={{ transform: reviewOpen ? 'rotate(180deg)' : undefined }} />
            </button>
          </>
        )}
      </div>
      {reviewOpen && (
        <ul className="absolute bottom-full left-0 right-0 mb-1 max-h-48 overflow-y-auto rounded-xl border border-border bg-surface shadow-modal z-30 text-[12px]">
          {ledger.files.map((f) => (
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
          ))}
        </ul>
      )}
    </div>
  )
}