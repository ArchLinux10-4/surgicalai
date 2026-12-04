import React, { useState, useRef, useEffect, useCallback, Component } from 'react'
import { useAppStore, type BrowserShot, type PickedElementRef, type LiveEditCardState } from '../stores/appStore'
import { api, type SteerStream } from '../api/client'
import { toast } from '../lib/toast'
import { attachPlanBuild, handleBuildEvent } from '../lib/planBuildAttach'
import { InlineDiffCard } from './InlineDiffCard'
import { LiveEditCard } from './LiveEditCard'
import { NewFileCard } from './NewFileCard'
import { AssistantMarkdown } from './AssistantMarkdown'
import { stripInternalTags } from '../lib/prepareAssistantMarkdown'
import { phaseForProgress, phaseLabel, phaseRank } from '../api/streamEvents'
import { SessionFilesTray } from './SessionFilesTray'
import { GitHubBranchChip } from './GitHubBranchChip'
import { RepoChip } from './Repositories'
import { PickedElementsTray } from './PickedElementsTray'
import { CollapseHint, ComposerPastedTray, UserMessageBody } from './PastedBlocks'
import { QueuedMessagesTray } from './QueuedMessagesTray'
import { messageTitle, newPastedId, parsePastedBlocks, serializePastedBlocks, shouldPillPaste, stripPastedMarkers, pastedTotalChars, PASTE_WARN_CHARS, type PastedBlock } from '../lib/pastedBlocks'
import type { SteerQueueItem } from '../stores/appStore'

const NO_PASTED: PastedBlock[] = []
const NO_QUEUE: SteerQueueItem[] = []
import { refreshRepoBranch } from './GitTerminalDock'
import { AgentMissionControl } from './AgentMissionControl'
import { PlanTracker, requestPlanBuild } from './PlanTracker'
import { PlanPane } from './PlanPane'
import { BrowserTab } from '../browser/BrowserTab'
import { BrowserApplyReload } from '../browser/BrowserApplyReload'
import { planStatusBadge, planTabKey, shouldQueueAfterStart } from '../lib/planTab'
import { PlanQuestionsCard } from './PlanQuestionsCard'
import { BuildLiveStack, BuildRunHeader } from '../buildux'
import { normalizeQuestions } from '../lib/planQuestions'
import { useTaskPolling } from '../hooks/useTaskPolling'
import type { SessionFile, SmartResult } from '../types'
import { AccountTree, Add, AdsClick, AttachFile, AttachMoney, AutoFixHigh, Biotech, Bolt, BugReport, Close, Delete, Description, DoneAll, LightbulbOutlined, Lock, Psychology, Search, Security, Send, Warning } from '@mui/icons-material';
import { VoiceButton } from './VoiceButton'
import { validateFileSize } from '../utils/fileValidation'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { runWithConcurrency, retryRateLimited, UPLOAD_CONCURRENCY } from '../lib/uploadQueue'
import { clientLog } from '../lib/clientLog'
import { ApplyProgressStrip } from './ApplyProgressStrip'
import type { ApplyProgress } from '../lib/applyProgress'
import { applyStageLabel } from '../lib/applyProgress'
import { migrateLocalApplied, splitPendingChanges, supersededKeysByMessage } from '../lib/diffChange'
import { applyChanges as runApply, applyFailureCopy, notifyApplied } from '../hooks/useApplyChange'
import { ToolActivityFeed } from './ToolActivityFeed'
import { finalizeTrail, modelFamily, turnWallMs } from '../lib/toolActivity'
import type { ToolRow } from '../types'

function snapshotTools(sessionId: string): ToolRow[] | undefined {
  const rows = finalizeTrail(useAppStore.getState().toolActivity[sessionId]?.rows ?? [])
  return rows.length ? rows : undefined
}

function snapshotTaskTools(sessionId: string, taskId: string): ToolRow[] | undefined {
  const rows = (useAppStore.getState().toolActivity[sessionId]?.rows ?? []).filter(row => row.taskId === taskId)
  const done = finalizeTrail(rows)
  return done.length ? done : undefined
}


// ── Chat mode selector ────────────────────────────────────────────────────────
// Explicit user-selected intent (like Cursor/Copilot/Cline). Ask/Plan stream a
// plain answer with no edit pipeline; Edit/Agent are the existing code paths.
type ChatMode = 'edit' | 'ask' | 'plan' | 'agent'

const MODE_META: Record<ChatMode, { icon: typeof AutoFixHigh; label: string; desc: string }> = {
  edit:  { icon: AutoFixHigh,       label: 'Edit',  desc: 'Code edits with QA review' },
  ask:   { icon: LightbulbOutlined, label: 'Ask',   desc: 'Questions & research — no edits' },
  plan:  { icon: Description,       label: 'Plan',  desc: 'Implementation plan — no edits' },
  agent: { icon: AccountTree,       label: 'Agent', desc: 'Multi-agent task breakdown (Claude)' },
}
const CHAT_MODES: ChatMode[] = ['edit', 'ask', 'plan', 'agent']
// Per-mode accent color — all existing theme tokens (tailwind.config.js), no new
// colors introduced. Edit stays neutral (it's the baseline/default action).
// `dot` is a separate literal (not derived via string replace) so Tailwind's
// static content scanner can see every class name it needs to generate.
const MODE_COLOR: Record<ChatMode, { text: string; bg: string; border: string; dot: string }> = {
  edit:  { text: 'text-muted/70', bg: 'bg-overlay/60',  border: 'border-border/80', dot: 'bg-muted/70' },
  ask:   { text: 'text-accent',   bg: 'bg-accent/15',   border: 'border-accent/50', dot: 'bg-accent' },
  plan:  { text: 'text-purple',   bg: 'bg-purple/15',   border: 'border-purple/50', dot: 'bg-purple' },
  agent: { text: 'text-orange',   bg: 'bg-orange/15',   border: 'border-orange/50', dot: 'bg-orange' },
}

// ── Cost indicator for model picker ───────────────────────────────────────────
function ModelCostIndicator({ cost }: { cost?: number }) {
  if (!cost) return null
  const filled = cost
  const empty = 4 - cost
  return (
    <span className="inline-flex items-center ml-1.5" title={`Cost tier: ${cost}/4`}>
      {Array.from({ length: filled }, (_, i) => (
        <AttachMoney key={`f${i}`} sx={{ fontSize: 11, color: cost >= 4 ? '#ef4444' : cost >= 3 ? '#f59e0b' : '#22c55e', marginLeft: '-3px' }} />
      ))}
      {Array.from({ length: empty }, (_, i) => (
        <AttachMoney key={`e${i}`} sx={{ fontSize: 11, opacity: 0.2, marginLeft: '-3px' }} />
      ))}
    </span>
  )
}

// ── Apply All Button — applies every unapplied change across all messages ─────
function ApplyAllButton({ messages, sessionId, sessionFiles, setSessionFiles }: {
  messages: any[]
  sessionId: string
  sessionFiles: SessionFile[]
  setSessionFiles: (files: SessionFile[]) => void
}) {
  const [applying, setApplying] = useState(false)
  const [done, setDone]         = useState(false)
  const [appliedIds, setAppliedIds] = useState<Set<string>>(new Set())
  const [applyProgress, setApplyProgress] = useState<ApplyProgress | null>(null)
  const [applyStartedAt, setApplyStartedAt] = useState(0)

  // Fetch applied IDs from DB on mount + re-sync when individual cards apply changes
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

  // Collect all messages with surgical data
  const pendingMessages = messages.filter(m =>
    (m.message_type === 'natural_result' || m.message_type === 'surgical_result') &&
    m.surgical_data
  )

  if (pendingMessages.length === 0) return null

  // Count only UNAPPLIED real diffs — same classifier as the click handler
  // (ghost/no-op diffs + local applied/skipped + DB applied are excluded).
  // QA-blocked changes are NOT bulk-applyable: the per-row checkbox disables them
  // (see InlineDiffCard), so Apply All must respect the same gate. We track clean
  // (applyable) vs flagged (QA-blocked) separately so the button can show the split.
  const latestByFile = new Map<string, string>()
  for (const msg of pendingMessages) {
    try {
      const parsed: SmartResult = JSON.parse(msg.surgical_data)
      for (const fileData of Object.values(parsed.changes_by_file || {})) {
        const name = (fileData as any)?.filename
        if (name) latestByFile.set(name, msg.id)
      }
    } catch {}
  }
  let cleanChanges   = 0
  let flaggedChanges = 0
  const fileSet      = new Set<string>()
  for (const msg of pendingMessages) {
    try {
      const result: SmartResult = JSON.parse(msg.surgical_data)
      for (const [fname, fd] of Object.entries(result.changes_by_file || {})) {
        const name = (fd as any)?.filename || fname
        if (latestByFile.get(name) !== msg.id) continue
        const { clean, flagged } = splitPendingChanges(
          (fd as any)?.changes || [],
          appliedIds,
          sessionId,
        )
        cleanChanges   += clean.length
        flaggedChanges += flagged.length
        if (clean.length > 0) fileSet.add(fname)
      }
      // new_files are not edits — don't count them as changes to apply
    } catch {}
  }
  const totalFiles = fileSet.size

  // Nothing clean to bulk-apply → hide the button (flagged changes stay visible
  // on their individual cards for manual review).
  if (cleanChanges + flaggedChanges === 0) return null

  const handleApplyAll = async () => {
    const started = Date.now()
    clientLog('apply_all_started', {
      cleanChanges,
      flaggedChanges,
      totalFiles,
    }, sessionId)
    setApplying(true)
    setApplyStartedAt(started)
    setApplyProgress({
      stage: 'reading',
      label: applyStageLabel('reading'),
      detail: `Preparing ${cleanChanges} change${cleanChanges !== 1 ? 's' : ''} across ${totalFiles} file${totalFiles !== 1 ? 's' : ''}…`,
      fraction: 0,
    })
    let wroteDisk = false
    let appliedFiles   = 0
    let failed         = 0
    let appliedChanges = 0
    let rescuedChanges = 0
    let failedChanges  = 0
    let skippedLocked  = 0
    let firstFailReason = ''
    let fileCursor = 0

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

        // Apply edits per file
        for (const [, fileData] of Object.entries(result.changes_by_file || {})) {
          const fd = fileData as any
          if (!fd?.changes?.length) continue
          if (fd.filename && latestByFile.get(fd.filename) !== msg.id) continue
          // ── file_id recovery net ──────────────────────────────────────
          // Apply is keyed on the session_files row id. A pipeline producer
          // that never persisted its content emits file_id: "" — this used to
          // `continue` here, so Apply All skipped the file in total silence
          // and the user was told "Applied 0 changes" or nothing at all.
          // Recover the id by filename; only if that also fails do we count
          // it as a real, reported failure. Proven in session d021ff07.
          const fdFileId: string =
            fd.file_id ||
            sessionFiles.find(f => f.filename === fd.filename)?.id ||
            ''
          if (!fdFileId) {
            failed++
            clientLog('apply_all_missing_file_id', {
              filename: fd.filename || '',
            }, sessionId)
            if (!firstFailReason) {
              firstFailReason =
                `${fd.filename || 'file'} is not attached to this session ` +
                `(no file id) — re-upload it and apply again`
            }
            continue
          }
          // Only bulk-apply QA-clean real diffs that are not already applied
          // (DB or local) or skipped — same splitPendingChanges as the label.
          const { clean, flagged } = splitPendingChanges(
            fd.changes,
            appliedIds,
            sessionId,
          )
          const applyChanges = [...clean, ...flagged]
          if (applyChanges.length === 0) continue
          // Mutual exclusion with individual diff-card Apply buttons — see
          // fileApplyLock.ts for the proven race this closes. If a diff card
          // is already applying this exact file right now, skip it this
          // round rather than racing on a stale content snapshot; it will
          // simply no longer need Apply All once the other apply finishes.
          if (!acquireApplyLock(fdFileId)) {
            skippedLocked++
            clientLog('apply_all_file_lock_busy', {
              filename: fd.filename || '',
              fileId: fdFileId,
            }, sessionId)
            continue
          }
          fileCursor += 1
          const fileFracBase = totalFiles > 0 ? (fileCursor - 1) / totalFiles : 0
          const fileFracStep = totalFiles > 0 ? 1 / totalFiles : 1
          try {
            setApplyProgress({
              stage: 'reading',
              label: applyStageLabel('reading'),
              detail: `File ${fileCursor}/${totalFiles}: reading ${fd.filename}…`,
              fraction: fileFracBase + fileFracStep * 0.15,
            })
            const current = await api.sessionFiles.get(sessionId, fdFileId)
            setApplyProgress({
              stage: 'applying',
              label: applyStageLabel('applying'),
              detail: `File ${fileCursor}/${totalFiles}: applying ${applyChanges.length} change${applyChanges.length !== 1 ? 's' : ''} to ${fd.filename}…`,
              fraction: fileFracBase + fileFracStep * 0.45,
            })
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
              setApplyProgress({
                stage: 'saving',
                label: applyStageLabel('saving'),
                detail: `File ${fileCursor}/${totalFiles}: saving ${fd.filename}…`,
                fraction: fileFracBase + fileFracStep * 0.8,
              })
              const saved = await api.sessionFiles.update(sessionId, fdFileId, applied.modified_content,
                `Applied ${applyChanges.length} change${applyChanges.length !== 1 ? 's' : ''}`)
              if (saved?.written_to_disk) wroteDisk = true
              appliedFiles++
              appliedChanges += applied.applied_count ?? applyChanges.length
              rescuedChanges += applied.rescued_count ?? 0
              // Truthful accounting: the engine reports exactly which changes
              // failed — those stay UNAPPLIED so they remain visible/retryable.
              // Exception: "already_applied" entries are a structural
              // idempotency check (new_code already found in current file
              // content, done server-side — see surgical_editor.py), not a
              // real failure. Without this split, a change already applied
              // via a different diff card / a stale change.id would fail
              // every Apply All forever and keep showing as available.
              const allFailed = applied.failed_changes || []
              const alreadyAppliedIds = new Set(
                allFailed.filter((f: any) => f.already_applied).map((f: any) => f.change_id).filter(Boolean)
              )
              const realFailed = allFailed.filter((f: any) => !f.already_applied)
              const failedIds = new Set(realFailed.map((f: any) => f.change_id).filter(Boolean))
              failedChanges += realFailed.length
              if (realFailed.length > 0 && !firstFailReason) {
                firstFailReason = applyFailureCopy(realFailed[0]?.code) || realFailed[0]?.detail || realFailed[0]?.reason || ''
              }
              for (const ch of applyChanges) {
                if (ch?.id && (alreadyAppliedIds.has(ch.id) || !failedIds.has(ch.id))) {
                  markPromises.push(api.surgical.markApplied(sessionId, ch.id).catch(() => {}))
                }
              }
            }
            setApplyProgress({
              stage: 'applying',
              label: applyStageLabel('applying'),
              detail: `File ${fileCursor}/${totalFiles}: finished ${fd.filename}`,
              fraction: fileFracBase + fileFracStep,
            })
          } catch (e: any) {
            failed++
            clientLog('apply_all_file_failed', {
              filename: fd.filename || '',
              fileId: fdFileId,
              error: String(e?.message || e).slice(0, 240),
            }, sessionId)
            if (!firstFailReason) firstFailReason = e?.message || ''
          } finally {
            releaseApplyLock(fdFileId)
          }
        }
      }

      // Refresh file list
      setApplyProgress({
        stage: 'finishing',
        label: applyStageLabel('finishing'),
        detail: 'Refreshing session files…',
        fraction: 0.95,
      })
      const fresh = await api.sessionFiles.list(sessionId)
      setSessionFiles(fresh)

      // Wait for all DB marks to land before telling diff cards refresh
      setApplyProgress({
        stage: 'marking',
        label: applyStageLabel('marking'),
        detail: 'Recording applied status…',
        fraction: 0.98,
      })
      await Promise.all(markPromises)

      const rescuedNote = rescuedChanges > 0 ? ` (${rescuedChanges} AI-rescued)` : ''
      const lockedNote = skippedLocked > 0
        ? ` (${skippedLocked} file${skippedLocked !== 1 ? 's' : ''} skipped — already being applied elsewhere, try Apply All again in a moment)`
        : ''
      clientLog('apply_all_finished', {
        appliedFiles,
        appliedChanges,
        failedFiles: failed,
        failedChanges,
        skippedLocked,
        rescuedChanges,
        elapsedMs: Date.now() - started,
        firstFailReason: firstFailReason.slice(0, 200),
      }, sessionId)
      if (failed === 0 && failedChanges === 0) {
        if (appliedFiles === 0 && skippedLocked > 0) {
          toast.error(`Nothing applied — every clean file is currently being applied elsewhere. Try again in a moment.`)
        } else {
          const dest = wroteDisk ? 'Written to disk' : 'Saved to the session copy'
          toast.success(
            `${dest}. Applied ${appliedChanges} change${appliedChanges !== 1 ? 's' : ''} across ` +
            `${appliedFiles} file${appliedFiles !== 1 ? 's' : ''}${rescuedNote}${lockedNote}`
          )
          notifyApplied()
          if (skippedLocked === 0) setDone(true)
        }
      } else if (failedChanges > 0) {
        toast.error(
          `Applied ${appliedChanges}${rescuedNote}, but ${failedChanges} ` +
          `change${failedChanges !== 1 ? 's' : ''} could not be applied${lockedNote}`,
          firstFailReason ? firstFailReason.slice(0, 200) : undefined
        )
        notifyApplied()
      } else {
        toast.error(
          `Applied ${appliedFiles} file(s) — ${failed} file(s) failed entirely${lockedNote}`,
          firstFailReason ? firstFailReason.slice(0, 200) : undefined
        )
      }
    } catch (e: any) {
      clientLog('apply_all_crashed', {
        error: String(e?.message || e).slice(0, 240),
        elapsedMs: Date.now() - started,
      }, sessionId)
      toast.error(e.message || 'Apply all failed')
    } finally {
      setApplying(false)
      setApplyProgress(null)
    }
  }

  if (done) return null

  return (
    <div className="flex flex-col gap-1.5 min-w-0">
      {applying && applyProgress && (
        <ApplyProgressStrip
          progress={applyProgress}
          startedAt={applyStartedAt}
          className="min-w-[260px] max-w-[420px]"
        />
      )}
      <button
        onClick={handleApplyAll}
        disabled={applying}
        className="flex items-center gap-2 px-3.5 py-2 rounded-xl border text-[12px] font-medium transition-all
                   bg-success/10 border-success/30 text-success
                   hover:bg-success/20 hover:border-success/50 hover:text-success
                   disabled:opacity-50 disabled:cursor-wait"
      >
        <DoneAll sx={{ fontSize: 14 }} />
        {applying
          ? (applyProgress?.label || 'Applying…')
          : flaggedChanges > 0
            ? `Apply All  ·  ${cleanChanges} clean change${cleanChanges !== 1 ? 's' : ''} ` +
              `(${flaggedChanges} QA-flagged, apply individually)`
            : `Apply All  ·  ${cleanChanges} change${cleanChanges !== 1 ? 's' : ''} across ${totalFiles} file${totalFiles !== 1 ? 's' : ''}`
        }
      </button>
    </div>
  )
}

// ── Helpers ───────────────────────────────────────────────
function getLanguage(filename: string): string {
  const ext = filename.split('.').pop()?.toLowerCase() || ''
  const m: Record<string, string> = {
    py: 'python', js: 'javascript', ts: 'typescript',
    tsx: 'typescriptreact', jsx: 'javascriptreact',
    go: 'go', rs: 'rust', java: 'java', cs: 'csharp',
    rb: 'ruby', php: 'php', swift: 'swift', kt: 'kotlin',
    html: 'html', css: 'css', json: 'json', md: 'markdown',
    sh: 'bash', sql: 'sql', yaml: 'yaml', yml: 'yaml', toml: 'toml',
  }
  return m[ext] || 'plaintext'
}

// ── AI avatar ─────────────────────────────────────────────
function AIAvatar() {
  return (
    <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-accent to-purple flex items-center justify-center flex-shrink-0 shadow-md shadow-accent/20">
      <Bolt sx={{ fontSize: 14 }} className="text-white" />
    </div>
  )
}

// ── Diff card error boundary ──────────────────────────────
class DiffCardBoundary extends Component<{ children: React.ReactNode }, { hasError: boolean; error: string; stack: string }> {
  constructor(props: any) {
    super(props)
    this.state = { hasError: false, error: '', stack: '' }
  }
  static getDerivedStateFromError(error: Error) {
    return { hasError: true, error: error.message, stack: '' }
  }
  componentDidCatch(_error: Error, info: { componentStack?: string }) {
    const frame = (info.componentStack || '').split('\n').map(line => line.trim()).find(Boolean) || ''
    this.setState({ stack: frame })
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="border border-danger/40 rounded-xl p-4 bg-danger/10 text-sm text-danger">
          <strong>Diff card error:</strong> {this.state.error}
          {this.state.stack && (
            <span className="text-xs text-danger mt-1 block font-mono">{this.state.stack}</span>
          )}
          <span className="text-xs text-danger mt-1 block">The change was planned but could not be displayed. Check the console for details.</span>
        </div>
      )
    }
    return this.props.children
  }
}

// ── Message bubble ────────────────────────────────────────
function CompactMarkerChip({ msg }: { msg: any }) {
  const [open, setOpen] = useState(false)
  const summary: string = msg.compact_summary || ''
  const count: number = msg.compact_count || 0
  const hasSummary = summary.trim().length > 0
  return (
    <div className="flex flex-col items-center py-2 px-4">
      <button
        type="button"
        onClick={() => hasSummary && setOpen(o => !o)}
        className={`flex items-center gap-1.5 px-3 py-1 bg-surface/60 border border-border/50 rounded-full ${hasSummary ? 'cursor-pointer hover:bg-surface/90' : 'cursor-default'}`}
        title={hasSummary ? 'Click to see exactly what was kept vs. condensed' : undefined}
      >
        <span className="text-[11px] text-muted/70">
          📦 Earlier conversation compacted{count ? ` (${count} messages)` : ''}
        </span>
        {hasSummary && <span className="text-[10px] text-muted/50">{open ? '▲ hide' : '▼ view summary'}</span>}
      </button>
      {open && hasSummary && (
        <div className="mt-2 max-w-[90%] w-full sm:w-[520px] text-[12px] leading-relaxed bg-surface/40 border border-border/40 rounded-lg p-3 whitespace-pre-wrap text-fg/80">
          <div className="text-[10px] uppercase tracking-wide text-muted/60 mb-1.5">
            What the model retained from the condensed history:
          </div>
          {summary}
        </div>
      )}
    </div>
  )
}

function MessageImpl({ msg, sessionId, onRetryWithQA, supersededKey = '' }: { msg: any; sessionId: string; onRetryWithQA?: (reportText: string) => void; supersededKey?: string }) {
  const isUser = msg.role === 'user'
  const isSurgical = msg.message_type === 'surgical_result'
  const isNaturalResult = msg.message_type === 'natural_result'
  const time = msg.created_at
    ? new Date(msg.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : ''
  const [copied, setCopied] = useState(false)
  // Dense chat: long agent markdown above Apply cards starts collapsed.
  const [narrativeOpen, setNarrativeOpen] = useState(false)
  const handleCopy = () => {
    const text = stripPastedMarkers(stripInternalTags(msg.content || ''))
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    })
  }

  // Compact marker chip — persisted (see backend __COMPACTION_EVENT__ rows),
  // so it survives reload. Clickable to reveal exactly what was kept in the
  // summary that replaced the older turns, instead of just a toast claiming
  // "compaction happened" with no way to audit what it did.
  if (msg.message_type === 'compact_marker') {
    return <CompactMarkerChip msg={msg} />
  }

  if (msg.message_type === 'dropped_stream') {
    return (
      <div className="mx-4 my-3 rounded-xl border border-warning/30 bg-warning/10 px-3.5 py-2.5">
        <p className="text-[13px] text-ink">{msg.content || 'The connection dropped before SurgicalAI answered.'}</p>
        {onRetryWithQA && msg._retryText && (
          <button
            type="button"
            onClick={() => onRetryWithQA(msg._retryText)}
            className="mt-2 text-[12px] font-semibold px-2.5 py-1 rounded-lg text-accent border border-accent/30"
          >
            Retry
          </button>
        )}
      </div>
    )
  }

  // A clarifying-question turn is often just a fence: the card renders it, so
  // don't leave an empty assistant bubble behind.
  if (msg.role === 'assistant' && !msg.message_type && msg.content
      && /```plan_questions/i.test(msg.content) && !stripInternalTags(msg.content)) {
    return null
  }

  let surgicalResult: SmartResult | null = null
  if ((isSurgical || isNaturalResult) && msg.surgical_data) {
    try { surgicalResult = JSON.parse(msg.surgical_data) } catch {}
  }

  // ── User bubble (right-aligned) ──
  if (isUser) {
    const { visibleText, elements: pickedCtx } = parsePickedElementsFromContent(msg.content || '')
    return (
      <div className="flex justify-end px-4 py-3 group">
        <div className="max-w-[78%]">
          <div className="flex items-center justify-end gap-2 mb-1">
            <span className="text-[10px] text-faint opacity-0 group-hover:opacity-100 transition-opacity">{time}</span>
            <span className="text-[11px] font-medium text-muted/70">You</span>
          </div>
          <UserMessageBody
            content={visibleText}
            steered={!!msg._steered || msg._steerStatus === 'applied'}
            sending={msg._steerStatus === 'sending'}
          />
          <PickedElementsInMessage elements={pickedCtx} />
        </div>
      </div>
    )
  }

  // ── AI bubble (left-aligned) ──
  return (
    <div className="flex items-start gap-3 px-4 py-4 group">
      <AIAvatar />
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 mb-2">
          <span className="text-[12px] font-semibold text-ink/80">SurgicalAI</span>
          {msg._model && <span className="text-[9px] font-mono text-muted/60 bg-overlay/50 px-1.5 py-0.5 rounded">{msg._model}</span>}
          {msg._aborted && <span className="text-[9px] font-medium text-danger/80 bg-danger/10 px-1.5 py-0.5 rounded">Stopped</span>}
          <span className="text-[10px] text-faint opacity-0 group-hover:opacity-100 transition-opacity">{time}</span>
        </div>

        {/* Tool trail persists with the message. Older history without one keeps the step list. */}
        {(msg._tools?.length || msg._thinking || (msg._steps && msg._steps.filter((s: string) => s !== 'Thinking...').length > 0)) && (
          <div className="mb-3 space-y-1">
            {msg._tools?.length ? (
              <ToolActivityFeed mode="done" rows={msg._tools} model={msg._model} wallMs={(msg as any)._turn_ms || turnWallMs(msg.created_at, msg._tools)} />
            ) : null}
            {msg._steps && (isSurgical || isNaturalResult) && (
              <PipelineTimeline steps={msg._steps} />
            )}
            {msg._steps && !msg._tools?.length && !(isSurgical || isNaturalResult) && (
              <PersistentSteps steps={msg._steps} />
            )}
            {msg._thinking && (
              <ThinkingBlock
                text={msg._thinking}
                isStreaming={false}
                sessionId={sessionId}
                label={`${modelFamily(msg._model).name} reasoning`}
              />
            )}
          </div>
        )}
        <SourcesRow sources={msg._sources} />

        {isSurgical && surgicalResult ? (
          <div className="space-y-3">
            {surgicalResult.recovered && (
              <div className="flex items-center gap-1.5 text-[11px] text-warning/90 px-2.5 py-1.5 bg-warning/10 rounded-lg border border-warning/25">
                Recovered after interruption — apply or re-send
              </div>
            )}
            <DiffCardBoundary>
              {surgicalResult.intent === 'create' ? (
                <NewFileCard result={surgicalResult} sessionId={sessionId} />
              ) : (
                <InlineDiffCard result={surgicalResult} sessionId={sessionId} onRetryWithQA={onRetryWithQA} supersededIds={supersededKey ? supersededKey.split(',') : []} />
              )}
            </DiffCardBoundary>
          </div>
        ) : isNaturalResult ? (
          /* Natural result: dense narrative + Apply cards */
          <div className="space-y-3">
            {msg.content && (() => {
              const narrative = stripInternalTags(msg.content)
              const hasCards = Boolean(surgicalResult)
              const longNarrative = narrative.length > 280
              const collapseNarrative = hasCards && longNarrative && !narrativeOpen
              return (
                <div>
                  {collapseNarrative ? (
                    <button
                      type="button"
                      onClick={() => {
                        setNarrativeOpen(true)
                        clientLog('chat_narrative_toggled', {
                          open: true,
                          contentLen: narrative.length,
                          hasCards: true,
                        }, sessionId)
                      }}
                      className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg border border-border/50 bg-surface/40 text-left hover:bg-overlay/40 transition-colors"
                    >
                      <span className="text-[12px] text-muted truncate flex-1">
                        {narrative.replace(/\s+/g, ' ').slice(0, 120)}…
                      </span>
                      <span className="text-[11px] font-semibold text-accent flex-shrink-0">Show summary</span>
                    </button>
                  ) : (
                    <>
                      <AssistantMarkdown text={narrative} />
                      {hasCards && longNarrative && (
                        <button
                          type="button"
                          onClick={() => {
                            setNarrativeOpen(false)
                            clientLog('chat_narrative_toggled', {
                              open: false,
                              contentLen: narrative.length,
                              hasCards: true,
                            }, sessionId)
                          }}
                          className="mt-1 text-[11px] font-semibold text-muted hover:text-ink"
                        >
                          Hide summary
                        </button>
                      )}
                    </>
                  )}
                </div>
              )
            })()}
            {surgicalResult && (
              <>
                {surgicalResult.recovered && (
                  <div className="flex items-center gap-1.5 text-[11px] text-warning/90 px-2.5 py-1.5 bg-warning/10 rounded-lg border border-warning/25">
                    Recovered after interruption — apply or re-send
                  </div>
                )}
                <DiffCardBoundary>
                  {surgicalResult.intent === 'create' ? (
                    <NewFileCard result={surgicalResult} sessionId={sessionId} />
                  ) : (
                    <InlineDiffCard result={surgicalResult} sessionId={sessionId} onRetryWithQA={onRetryWithQA} supersededIds={supersededKey ? supersededKey.split(',') : []} />
                  )}
                </DiffCardBoundary>
              </>
            )}
          </div>
        ) : (
          <AssistantMarkdown text={stripInternalTags(msg.content)} />
        )}

        {/* Copy button — hover-reveal, bottom-right of AI bubble */}
        {!isUser && msg.content && (
          <div className="flex justify-end mt-1.5 opacity-0 group-hover:opacity-100 transition-opacity">
            <button
              onClick={handleCopy}
              className="flex items-center gap-1 text-[11px] text-muted/60 hover:text-ink/70 transition-colors px-2 py-0.5 rounded hover:bg-overlay/50"
              title="Copy response"
            >
              {copied ? (
                <><span>✓</span><span>Copied</span></>
              ) : (
                <><span>⎘</span><span>Copy</span></>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

const Message = React.memo(MessageImpl, (prev, next) => (
  prev.sessionId === next.sessionId
  && prev.onRetryWithQA === next.onRetryWithQA
  && prev.msg.id === next.msg.id
  && prev.msg.content === next.msg.content
  && prev.msg.metadata === next.msg.metadata
  && prev.msg.surgical_data === next.msg.surgical_data
  && prev.msg.message_type === next.msg.message_type
  && prev.supersededKey === next.supersededKey
))

// ── Streaming bubble with thinking trail ──────────────────
// ── Claude Thinking Block ─────────────────────────────────
function ThinkingBlock({ text, isStreaming, sessionId, label }: { text: string; isStreaming: boolean; sessionId?: string; label?: string }) {
  const [expanded, setExpanded] = useState(isStreaming)
  // Tracks whether the user has explicitly clicked the toggle for *this*
  // streaming turn. Claude's thinking often fires several thinking_start/
  // thinking_end pairs within one turn (one pair per phase — e.g. think,
  // call the web_search tool during Research, think again, answer). Each
  // pair used to flip `isStreaming` false→true, and the old effect below
  // force-synced `expanded` to match on *every* flip — wiping out whatever
  // the user had just clicked open or closed. That's the "thinking keeps
  // closing/resetting" bug, worst during Research because native web
  // search is exactly what injects those extra mid-turn phase toggles.
  //
  // Fix: only ever auto-*expand* on the rising edge (thinking resumes) and
  // only if the user hasn't touched the toggle yet this turn. Never
  // auto-collapse mid-stream — a real end-of-turn unmounts this whole
  // component (see StreamingBubble's isStreaming-gated render + the
  // separate isStreaming={false} instance used for finalized messages), so
  // there is nothing to reset once the turn truly ends.
  const userToggledRef = useRef(false)
  const boxRef = useRef<HTMLDivElement>(null)
  const followRef = useRef(true)
  const adjustingRef = useRef(false)

  useEffect(() => {
    if (isStreaming && !userToggledRef.current) setExpanded(true)
  }, [isStreaming])

  useEffect(() => {
    if (!isStreaming || !expanded) return
    const box = boxRef.current
    if (!box) return
    const onScroll = () => {
      if (adjustingRef.current) return
      followRef.current = box.scrollHeight - box.scrollTop - box.clientHeight <= 24
    }
    box.addEventListener('scroll', onScroll, { passive: true })
    if (followRef.current && box.scrollHeight - box.scrollTop - box.clientHeight > 1) {
      adjustingRef.current = true
      box.scrollTop = box.scrollHeight
      adjustingRef.current = false
    }
    return () => box.removeEventListener('scroll', onScroll)
  }, [text, isStreaming, expanded])

  const handleToggle = () => {
    userToggledRef.current = true
    setExpanded(prev => {
      const next = !prev
      clientLog('thinking_block_toggled', { expanded: next, isStreaming }, sessionId || '')
      return next
    })
  }

  const [staleSec, setStaleSec] = useState(0)
  const lastChangeRef = useRef(Date.now())
  const lastLenRef = useRef(text.length)
  useEffect(() => {
    if (text.length !== lastLenRef.current) {
      lastLenRef.current = text.length
      lastChangeRef.current = Date.now()
      setStaleSec(0)
    }
  }, [text])
  useEffect(() => {
    if (!isStreaming) {
      setStaleSec(0)
      return
    }
    const timer = window.setInterval(() => {
      const gap = Date.now() - lastChangeRef.current
      setStaleSec(gap >= 2000 ? Math.round(gap / 1000) : 0)
    }, 500)
    return () => window.clearInterval(timer)
  }, [isStreaming])

  if (!text && !isStreaming) return null

  return (
    <div className="mb-3">
      <button
        onClick={handleToggle}
        className="flex items-center gap-2 text-xs text-purple hover:text-purple transition-colors"
      >
        <span className={`transform transition-transform duration-200 ${expanded ? 'rotate-90' : ''}`}>▶</span>
        <Psychology sx={{ fontSize: 12 }} />
        {isStreaming ? (
          <span className="flex items-center gap-1.5">
            Thinking<span className="animate-pulse">…</span>
          </span>
        ) : (
          <span>{label || 'Reasoning'} ({text.length.toLocaleString()} characters)</span>
        )}
      </button>
      {expanded && text && (
        <div ref={boxRef} className="mt-2 ml-5 pl-3 border-l-2 border-purple/30 text-[12px] text-muted/90 whitespace-pre-wrap max-h-80 overflow-y-auto overscroll-contain leading-relaxed font-mono">
          {text}
          {isStreaming && <span className="inline-block w-1.5 h-3 bg-purple/60 rounded-sm ml-0.5 animate-pulse" />}
          {isStreaming && staleSec > 0 && (
            <div className="mt-1 text-purple/80">Still working {staleSec}s</div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Claude web-search citations — persisted `msg._sources` (see backend
//    routers/chat.py get_messages, which reads them straight back out of
//    chat_messages.metadata so a reload shows exactly what was cited live).
function SourcesRow({ sources }: { sources?: Array<{ url: string; title: string; domain: string; page_age?: string | null }> }) {
  if (!sources?.length) return null
  return (
    <div className="mb-3">
      <div className="flex items-center gap-1.5 text-[11px] text-muted/70 mb-1.5">
        <Search sx={{ fontSize: 12 }} />
        <span className="font-medium">Sources</span>
        <span className="text-muted/40">·</span>
        <span>{sources.length} result{sources.length !== 1 ? 's' : ''}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {sources.map((s, i) => (
          <a
            key={s.url || i}
            href={s.url}
            target="_blank"
            rel="noopener noreferrer"
            title={s.title}
            className="group flex items-center gap-1.5 max-w-[220px] px-2.5 py-1 rounded-full bg-overlay/60 border border-border/50 hover:border-sky-500/40 hover:bg-sky-500/10 transition-colors"
          >
            <span className="w-3.5 h-3.5 rounded-full bg-sky-500/15 flex items-center justify-center flex-shrink-0 text-[8px] font-bold text-sky-400">
              {(s.domain || s.title || '?')[0]?.toUpperCase()}
            </span>
            <span className="text-[11px] text-ink/80 group-hover:text-sky-400 truncate">
              {s.domain || s.title}
            </span>
          </a>
        ))}
      </div>
    </div>
  )
}

// ── Persistent steps trail (shown on non-surgical completed messages) ────
function PersistentSteps({ steps }: { steps: string[] }) {
  const [expanded, setExpanded] = useState(false)
  const allSteps = steps.filter(s => s !== 'Thinking...')
  if (!allSteps.length) return null
  return (
    <div className="mb-2">
      <button
        onClick={() => setExpanded(e => !e)}
        className="text-[11px] text-muted/70 hover:text-ink/80 flex items-center gap-1 transition-colors"
      >
        <span>{expanded ? '▾' : '▸'}</span>
        <span>{allSteps.length} step{allSteps.length !== 1 ? 's' : ''} completed</span>
      </button>
      {expanded && (
        <div className="mt-1.5 pl-3 border-l-2 border-border/60 space-y-1">
          {allSteps.map((step, i) => (
            <div key={i} className="text-[11px] text-muted/70 flex items-center gap-1.5">
              <span className="text-success/80">✓</span>
              <span>{step}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── Pipeline Phase Timeline ─────────────────────────────────────────────
// Structured phase indicator for surgical edits: Analyze → Code → QA → Done
// Replaces raw step list with visual pipeline. Always visible, no collapse.
//
// Phase-text catalogue below must cover BOTH progress-string sources:
//  (a) the legacy per-symbol pipeline ("Parsing file structure...",
//      "Narrowing: ...", "found N symbols") — Claude/GPT's original path.
//  (b) the native-tool agent loop ("✍️ Writing code changes...",
//      "🔍 Searching codebase...", "Loading:", "🐙 GitHub:",
//      "Checking history:") — shared by Claude/GPT/Grok when native tools
//      are used (pipeline.py's agent loop, ~L16620+), but in practice this
//      is Grok's primary edit path.
//
// Bug fixed here (Grok phase UI — proven from real pipeline.py progress
// strings, not guessed): the (b) strings were NEVER matched by the old
// regexes. "✍️ Writing code changes..." does not contain "preparing code",
// and "Loading:"/"🔍 Searching codebase"/"🐙 GitHub:"/"Checking history:"
// don't contain "loaded:" or any analyze-phase keyword. Result: while Grok
// was doing real, possibly multi-minute work (search/load/github/write),
// `reached` never advanced past the isLive-default fallback of 1 (Analyze)
// — the UI showed "Analyze" pulsing the entire time. The FIRST progress
// string that ever matched anything was the QA one ("Running QA on N
// change(s)...", already matched by the qa regex below), which could arrive
// seconds before the stream's `done` event. So the user saw: Analyze frozen
// for the whole real duration, then Code+QA+Done all resolve within the
// last couple of live renders — i.e., exactly the "everything flashes at
// lightning speed at the end" report. Fix is additive-only: widen the
// existing regexes to also recognize the native-tool-loop strings, so the
// timeline advances in real time as Grok actually works, instead of relying
// on the old catch-all default. No existing match is removed or narrowed.
const _unmatchedPhaseTextSeen = new Set<string>()
function _logUnmatchedPhaseText(s: string) {
  if (_unmatchedPhaseTextSeen.has(s) || _unmatchedPhaseTextSeen.size > 200) return
  _unmatchedPhaseTextSeen.add(s)
  clientLog('pipeline_timeline_unmatched_progress', { text: s.slice(0, 200) })
}

function PipelineTimeline({ steps, isLive = false, phase = 0 }: { steps: string[]; isLive?: boolean; phase?: number }) {
  const filtered = steps.filter(s => s !== 'Thinking...')
  if (!filtered.length && phase === 0) return null

  let reached = phase
  let healed = false
  let qaScore = ''
  let qaIcon = ''

  for (const s of filtered) {
    const found = phaseForProgress(s)
    if (found === 'analyze') reached = Math.max(reached, 1)
    if (found === 'code') reached = Math.max(reached, 2)
    if (found === 'qa') reached = Math.max(reached, 3)
    if (!found && s !== 'Working...') _logUnmatchedPhaseText(s)
    if (/🔁|surgeon retry|auto.fix|fixing blocked/i.test(s))
      healed = true
    const scoreMatch = s.match(/score:\s*(\d+)/)
    const iconMatch = s.match(/QA\s*(✅|⚠️|🚫|⏭)/)
    if (scoreMatch) qaScore = scoreMatch[1] + '/10'
    if (iconMatch) qaIcon = iconMatch[1]
  }

  // When stream is done and we reached at least code phase, mark as done
  if (!isLive && reached >= 2) reached = 4
  // If live and we have steps but nothing matched, default to analyze
  if (isLive && reached === 0 && filtered.length > 0) reached = 1

  // Build QA label
  const qaLabel = healed && isLive && reached === 3
    ? 'Auto-Healing...'
    : `${healed ? '🔁 ' : ''}QA${qaScore ? ` ${qaScore}` : ''}${qaIcon ? ` ${qaIcon}` : ''}`

  const phases = [
    { label: 'Analyze', n: 1 },
    { label: 'Code', n: 2 },
    { label: qaLabel, n: 3, isHeal: healed && isLive && reached === 3 },
    { label: 'Done', n: 4 },
  ]

  return (
    <div className="flex items-center gap-1 mb-2 py-1">
      {phases.map((p, i) => {
        const done = isLive ? p.n < reached : p.n <= reached
        const active = isLive && p.n === reached

        const textCls = done
          ? 'text-success'
          : active
            ? p.isHeal ? 'text-amber-400' : 'text-accent'
            : 'text-muted/40'

        const pillBg = done
          ? 'bg-success/8'
          : active
            ? p.isHeal
              ? 'bg-amber-500/10 shadow-sm shadow-amber-500/20'
              : 'bg-accent/10 shadow-sm shadow-accent/20'
            : ''

        const dotCls = done
          ? 'bg-success'
          : active
            ? `${p.isHeal ? 'bg-amber-500' : 'bg-accent'} animate-pulse`
            : 'bg-muted/30'

        return (
          <React.Fragment key={i}>
            {i > 0 && (
              <div className={`h-px w-3 sm:w-5 ${done || active ? 'bg-success/30' : 'bg-border/30'}`} />
            )}
            <span className={`flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full whitespace-nowrap ${textCls} ${pillBg}`}>
              {done && <span>✓</span>}
              {active && <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${dotCls}`} />}
              {p.label}
            </span>
          </React.Fragment>
        )
      })}
    </div>
  )
}

function StreamingBubble({ content, progress, progressHistory, thinkingText, isThinking, isBuildingEdit, webSearchLive, sessionId, model, phase = 0, mode }: { content: string; progress: string; progressHistory?: string[]; thinkingText?: string; isThinking?: boolean; isBuildingEdit?: boolean; webSearchLive?: { searching: boolean; query?: string } | null; sessionId?: string; model?: string; phase?: number; mode?: string }) {
  const liveOrder = useAppStore((s) => (sessionId ? s.liveEditOrder[sessionId] : undefined))
  const liveMap = useAppStore((s) => (sessionId ? s.liveEdits[sessionId] : undefined))
  const activity = useAppStore((s) => (sessionId ? s.toolActivity[sessionId] : undefined))
  const liveCards: LiveEditCardState[] = []
  for (const id of liveOrder || []) {
    const card = liveMap?.[id]
    if (card) liveCards.push(card)
  }
  const toolRows = activity?.rows ?? []
  const webRowRunning = toolRows.some(row => row.kind === 'web' && (row.status === 'running' || row.status === 'waiting'))

  return (
    <div className="flex items-start gap-3 px-4 py-4">
      {/* Pulsing avatar while streaming */}
      <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-accent to-purple flex items-center justify-center flex-shrink-0 shadow-md shadow-accent/20 animate-pulse">
        <Bolt sx={{ fontSize: 14 }} className="text-white" />
      </div>

      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 mb-2">
          <span className="text-[12px] font-semibold text-ink/80">SurgicalAI</span>
          {webSearchLive?.searching && !webRowRunning && (
            <span className="text-[11px] flex items-center gap-1.5 px-2 py-0.5 rounded-full border font-medium text-accent bg-accent/10 border-accent/25">
              <span className="w-1.5 h-1.5 rounded-full bg-accent motion-safe:animate-pulse" />
              <Search sx={{ fontSize: 12 }} />
              {webSearchLive.query ? `Searching: “${webSearchLive.query}”` : 'Searching the web…'}
            </span>
          )}
        </div>

        {mode !== 'ask' && mode !== 'plan' && (
          <PipelineTimeline steps={progressHistory || []} isLive phase={phase} />
        )}
        <ToolActivityFeed
          mode="live"
          rows={toolRows}
          startedAt={activity?.startedAt}
          model={model}
          content={content}
          progress={progress}
          phaseLabel={phaseLabel(phase)}
          isThinking={isThinking}
          isBuildingEdit={isBuildingEdit || liveCards.some(card => card.status === 'writing')}
        />

        {/* Claude thinking block */}
        {(thinkingText || isThinking) && (
          <ThinkingBlock text={thinkingText || ''} isStreaming={!!isThinking} sessionId={sessionId} />
        )}

        {/* Building edit indicator — shown while parsing a <surgical_edit> block */}
        {liveCards.length > 0 ? (
          <div className="flex flex-col">
            {liveCards.map((card) => (
              <LiveEditCard key={card.id} card={card} />
            ))}
          </div>
        ) : isBuildingEdit ? (
          <div className="flex items-center gap-2 my-2 px-3 py-2 bg-warning/10 border border-warning/25 rounded-lg text-[12px] text-warning/90">
            <span className="w-2 h-2 rounded-full bg-warning animate-pulse flex-shrink-0" />
            Preparing code change...
          </div>
        ) : null}

        {content ? (
          <AssistantMarkdown text={content} streaming />
        ) : (
          <span className="inline-block w-2 h-[1.1em] bg-accent/80 rounded-sm align-text-bottom animate-pulse" />
        )}
      </div>
    </div>
  )
}

// ── File type icon helper ─────────────────────────────────
function getFileIcon(file: SessionFile) {
  const ext = file.filename.split('.').pop()?.toLowerCase() || ''
  const fileType = (file as any).file_type || ''
  if (fileType === 'image' || ['png','jpg','jpeg','webp','gif','bmp'].includes(ext)) {
    return '🖼️'
  }
  if (fileType === 'pdf' || ext === 'pdf') return '📄'
  if (fileType === 'csv' || ext === 'csv') return '📊'
  if (fileType === 'excel' || ['xlsx','xls'].includes(ext)) return '📊'
  return null // use FileCode icon (existing behavior)
}

// ── File chip ─────────────────────────────────────────────
function FileChip({ file, onRemove }: { file: SessionFile; onRemove: () => void }) {
  const langColors: Record<string, string> = {
    python: 'text-accent', typescript: 'text-accent', javascript: 'text-warning',
    go: 'text-accent', rust: 'text-orange', java: 'text-danger',
  }
  const color = langColors[file.language] || 'text-muted'
  const emojiIcon = getFileIcon(file)

  return (
    <div className="flex items-center gap-1.5 px-2.5 py-1 bg-surface border border-border rounded-lg group">
      {emojiIcon ? (
        <span className="text-[11px] leading-none">{emojiIcon}</span>
      ) : (
        <Description sx={{ fontSize: 11 }} className={color} />
      )}
      <span className="text-[12px] font-medium text-ink">{file.filename}</span>
      <span className="text-[10px] text-muted/70">{file.lines}L</span>
      {file.symbol_count > 0 && (
        <span className="text-[10px] text-faint">{file.symbol_count}⚡</span>
      )}
      <button
        onClick={onRemove}
        className="ml-0.5 opacity-0 group-hover:opacity-100 transition-opacity text-muted/70 hover:text-danger"
      >
        <Close sx={{ fontSize: 10 }} />
      </button>
    </div>
  )
}

// ── Empty state ───────────────────────────────────────────
function EmptyState({ onUpload }: { onUpload: () => void }) {
  return (
    <div className="flex flex-col items-center justify-center h-full px-8 py-12 text-center">
      <div className="w-16 h-16 rounded-2xl bg-accent/10 border border-accent/20 flex items-center justify-center mb-5">
        <Bolt sx={{ fontSize: 28 }} className="text-accent" />
      </div>
      <h2 className="text-base font-bold text-ink mb-2">SurgicalAI</h2>
      <p className="text-sm text-muted leading-relaxed mb-6 max-w-xs">
        Upload your code files, then describe what you want to change. The AI reads all your files and figures out exactly what to edit.
      </p>

      <button
        onClick={onUpload}
        className="flex items-center gap-2 px-4 py-2.5 bg-accent/20 text-accent border border-accent/30 rounded-xl text-sm font-semibold hover:bg-accent/30 transition-colors mb-6"
      >
        <AttachFile sx={{ fontSize: 15 }} /> Upload files to get started
      </button>

      <div className="w-full space-y-2 text-left">
        {[
          { ex: 'Upload settings.py', desc: 'then ask: "Add GPT-5 as a model option"' },
          { ex: 'Upload auth.ts, api.ts', desc: 'then ask: "Add rate limiting to all endpoints"' },
          { ex: 'Upload any code file', desc: 'then ask anything — edit, explain, review' },
        ].map(({ ex, desc }) => (
          <div key={ex} className="flex items-start gap-2.5 px-3 py-2 bg-surface/50 rounded-lg border border-border/50">
            <Description sx={{ fontSize: 12 }} className="text-accent mt-0.5 flex-shrink-0" />
            <div>
              <div className="text-[12px] font-semibold text-ink/80">{ex}</div>
              <div className="text-[11px] text-muted/70">{desc}</div>
            </div>
          </div>
        ))}
      </div>

      <div className="mt-6 w-full space-y-1.5 text-left">
        <div className="text-[10px] text-faint uppercase tracking-wider font-semibold mb-1">Keyboard shortcuts</div>
        {[
          ['⌘↵', 'Send'], ['⌘K', 'Focus input'], ['⌘N', 'New chat'], ['⌘P', 'Upload files'], ['Esc', 'Stop'],
        ].map(([key, desc]) => (
          <div key={key} className="flex items-center gap-2">
            <kbd className="px-1.5 py-0.5 rounded bg-surface border border-border text-[10px] font-mono text-muted">{key}</kbd>
            <span className="text-[11px] text-muted/70">{desc}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

/** Fold picked-element chips into the outgoing message text at send time
 *  only — the chips themselves never touch the textarea's visible value.
 *
 *  The appended context is still full text sent to the model (unchanged
 *  behavior), but it's wrapped in an unambiguous marker pair so the chat
 *  transcript can find it again — including after a page reload, since
 *  parsing reads straight from the persisted `msg.content` string rather
 *  than any client-only state. That lets the bubble show the same compact
 *  pill the user saw in the composer instead of a wall of raw HTML,
 *  with an explicit expand toggle to see the underlying snippet(s). */
const PICKED_CTX_START = '\n\n<!--PICKED_ELEMENTS_CONTEXT-->\n'
const PICKED_CTX_END = '\n<!--/PICKED_ELEMENTS_CONTEXT-->'

function appendPickedElementsContext(text: string, elements: PickedElementRef[], shots: BrowserShot[] = []): string {
  if (elements.length === 0 && shots.length === 0) return text
  const blocks = elements.map((el, i) => {
    const snippet = el.outerHTML.length > 800 ? el.outerHTML.slice(0, 800) + '…' : el.outerHTML
    const label = el.elId ? ` id="${el.elId}"` : ''
    const computed = el.computed
      ? `Computed: ${Object.entries(el.computed).slice(0, 12).map(([k, v]) => `${k}: ${v}`).join('; ')}`
      : null
    const react = el.react?.component
      ? `React component: ${el.react.component}${el.react.file ? ` (${el.react.file}${el.react.line ? ':' + el.react.line : ''})` : ''}`
      : null
    const source = el.source?.length
      ? `Source candidates: ${el.source.slice(0, 3).map((hit) => `${hit.file}:${hit.line}`).join(', ')}`
      : null
    const edits = el.styleEdits && Object.keys(el.styleEdits).length
      ? `Style edits: ${Object.entries(el.styleEdits).map(([k, v]) => `${k}: ${v}`).join('; ')}`
      : null
    return [
      `Element ${i + 1}${el.pageUrl ? ` (from ${el.pageUrl})` : ''}: <${el.tag}${label}>`,
      el.cssPath ? `CSS path: ${el.cssPath}` : null,
      react,
      computed,
      source,
      edits,
      '```html',
      snippet,
      '```',
      el.text ? `Visible text: "${el.text.slice(0, 200)}"` : null,
    ].filter(Boolean).join('\n')
  })
  const shotLines = shots.map((shot) => `Browser screenshot attached: ${shot.filename} (${shot.pageUrl})`)
  const body = [blocks.join('\n\n'), shotLines.join('\n')].filter(Boolean).join('\n\n')
  return `${text}${PICKED_CTX_START}${body}${PICKED_CTX_END}`
}

interface ParsedPickedElementCtx { tag: string; idLabel: string; text?: string; snippet: string }

/** Splits a message's stored content back into the part the user actually
 *  typed and the picked-element context blocks appended at send time.
 *  Returns elements: [] (and the content untouched) for any message that
 *  never had picked elements — including all pre-existing chat history. */
function parsePickedElementsFromContent(content: string): { visibleText: string; elements: ParsedPickedElementCtx[] } {
  const startIdx = content.indexOf(PICKED_CTX_START)
  if (startIdx === -1) return { visibleText: content, elements: [] }
  const endIdx = content.indexOf(PICKED_CTX_END, startIdx)
  if (endIdx === -1) return { visibleText: content, elements: [] }
  const visibleText = content.slice(0, startIdx)
  const raw = content.slice(startIdx + PICKED_CTX_START.length, endIdx)
  const elements = raw.split('\n\n').filter((block) => !block.startsWith('Browser screenshot attached:')).map((block) => {
    const tagMatch = block.match(/^Element \d+(?: \(from [^)]*\))?: <([a-zA-Z0-9-]+)/)
    const idMatch = block.match(/ id="([^"]*)"/)
    const textMatch = block.match(/Visible text: "([^"]*)"/)
    return {
      tag: tagMatch?.[1] || 'div',
      idLabel: idMatch ? `#${idMatch[1]}` : '',
      text: textMatch?.[1],
      snippet: block,
    }
  })
  return { visibleText, elements }
}

/** Read-only version of the composer's picked-element pill, shown inside a
 *  sent message. Stays exactly as compact as the composer chip by default;
 *  clicking any pill expands a details panel with the full HTML snippet(s)
 *  underneath, mirroring the existing compact-marker expand pattern. */
function PickedElementsInMessage({ elements }: { elements: ParsedPickedElementCtx[] }) {
  const [open, setOpen] = useState(false)
  if (elements.length === 0) return null
  return (
    <div className="mt-1.5">
      <div className="flex flex-wrap items-center gap-1.5 justify-end">
        {elements.map((el, i) => (
          <button
            key={i}
            onClick={() => setOpen((o) => !o)}
            title={el.text ? `"${el.text.slice(0, 120)}"` : 'Click to view HTML'}
            className="flex items-center gap-1.5 pl-2 pr-2 py-1 rounded-lg bg-accent/10 border border-accent/25 text-[11px] text-accent font-medium hover:bg-accent/15 transition-colors"
          >
            <AdsClick sx={{ fontSize: 13 }} className="shrink-0" />
            <span className="font-mono">&lt;{el.tag}&gt;{el.idLabel}</span>
          </button>
        ))}
        <span className="text-[10px] text-muted/50 cursor-pointer select-none" onClick={() => setOpen((o) => !o)}>
          {open ? '▲ hide' : '▼ expand'}
        </span>
      </div>
      {open && (
        <div className="mt-2 max-w-full text-[11px] leading-relaxed bg-surface/40 border border-border/40 rounded-lg p-3 whitespace-pre-wrap text-fg/80 font-mono text-left">
          {elements.map((e) => e.snippet).join('\n\n')}
        </div>
      )}
    </div>
  )
}

// ── Main Chat Panel ───────────────────────────────────────
export function ChatPanel() {
  const {
    activeSessions, setActiveSession, messages, addMessage, setMessages,
    isStreaming, setIsStreaming, streamingMessage, setStreamingMessage,
    streamProgress, setStreamProgress, sessions, setSessions, settings, setSettings,
    streamingSessions, setSessionStreaming, setSessionStreamingMessage, setSessionStreamProgress, clearSessionStream,
    sessionFiles, setSessionFiles, addSessionFile, removeSessionFile,
    agentTasks, setAgentTasks, updateAgentTask, clearAgentTasks, setTaskRunId, setTaskPreamble, setAgentPhase,
    applyPlanEvent, clearPlanTracker, setPlanTasks, setPlanRunId, setPlanPhase,
    pendingPlanQuestions,
    pendingChatInput, setPendingChatInput,
    browserOpen, setBrowserOpen, composerAppend,
    pickedElements, clearPickedElements, browserShots, clearBrowserShots,
    availableModels, refreshModels,
    setSettingsOpen, setSettingsInitialTab,
  } = useAppStore()
  const [provisionalEdits, setProvisionalEdits] = useState<Record<string, any>>({})
  const setProvisionalEdit = (sid: string, result: any) => {
    setProvisionalEdits(prev => {
      if (!result) {
        if (!prev[sid]) return prev
        const next = { ...prev }
        delete next[sid]
        return next
      }
      return { ...prev, [sid]: result }
    })
  }

  // Keep the agentic task list in sync with Claude's DB-backed progress while a
  // run is active (resilient fallback if the live stream drops mid-run).
  useTaskPolling(activeSessions)

  // A question card belongs to one session; never carry it across a switch.
  useEffect(() => {
    useAppStore.getState().clearPendingPlanQuestions()
  }, [activeSessions])

  // Restore Chat Plan tracker on session switch / reload. Own slice — does
  // not read or write agentTasks.
  useEffect(() => {
    if (!activeSessions) {
      clearPlanTracker()
      return
    }
    let cancelled = false
    const setPlanDocument = useAppStore.getState().setPlanDocument
    api.chat.getActivePlan(activeSessions).then((p) => {
      if (cancelled) return
      setPlanDocument({
        markdown: p?.markdown || '',
        title: p?.title || 'Plan',
        version: p?.version ?? null,
      })
      if (p?.run_id && p.tasks?.length) {
        setPlanRunId(p.run_id)
        setPlanTasks(p.tasks)
        setPlanPhase((p.phase as any) || 'ready')
        if (p.phase === 'implementing') {
          attachPlanBuild(activeSessions, p.run_id)
        }
      } else if (!(p?.markdown || '').trim()) {
        clearPlanTracker()
      } else {
        setPlanRunId(null)
        setPlanTasks([])
        setPlanPhase('idle')
      }
    }).catch(() => { if (!cancelled) clearPlanTracker() })
    return () => { cancelled = true }
  }, [activeSessions, clearPlanTracker, setPlanRunId, setPlanTasks, setPlanPhase])

  const [input, setInput] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [uploadingFiles, setUploadingFiles] = useState(false)
  const [isBuildingEdit, setIsBuildingEdit] = useState(false)
  const [isComposerExpanded, setIsComposerExpanded] = useState(false)

  // Holds an interrupted run detected on session load (pending tasks, none
  // running) — rendered as a Resume banner above the Mission Control panel.
  // Declared early: the session-switch effect below clears it.
  const [resumableRun, setResumableRun] = useState<{ sid: string; runId: string; tasks: any[] } | null>(null)

  // Anthropic credit-pause (session cb380321): remaining plan + held writes
  // are persisted server-side; poll until credits_ok, then enable Resume.
  // Declared early: the session-switch + poll effects below read these.
  const [creditPause, setCreditPause] = useState<{
    sid: string
    pauseId: string
    remainingCount: number
    completedEditCount: number
    heldWriteCount: number
    message: string
    creditsOk: boolean
    probing: boolean
  } | null>(null)
  const creditPausePollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  // Consume pending input injected from sidebar components (e.g. deploy watcher "Ask Claude to fix")
  useEffect(() => {
    if (pendingChatInput) {
      setInput(pendingChatInput)
      setPendingChatInput(null)
      setTimeout(() => textareaRef.current?.focus(), 50)
    }
  }, [pendingChatInput])

  const composerAppendSeen = useRef<string | null>(null)
  useEffect(() => {
    if (!composerAppend || composerAppendSeen.current === composerAppend.id) return
    composerAppendSeen.current = composerAppend.id
    setInput((prev) => prev.trim() ? `${prev.replace(/\s+$/, '')}\n${composerAppend.text}` : composerAppend.text)
    useAppStore.setState({ composerAppend: null })
    setTimeout(() => textareaRef.current?.focus(), 80)
  }, [composerAppend])

  // Resize the composer immediately when expand/collapse is toggled, so any
  // existing text reflows to fit the new max-height right away.
  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    const maxHeight = isComposerExpanded ? 480 : 200
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, maxHeight) + 'px'
  }, [isComposerExpanded])

  const [progressHistory, setProgressHistory] = useState<string[]>([])
  const [thinkingText, setThinkingText] = useState('')
  const [streamPhase, setStreamPhase] = useState(0)
  const [isThinking, setIsThinking] = useState(false)
  const [isCompacting, setIsCompacting] = useState(false)
  // ── Claude web-search live indicator (Ask/Plan's global toggle AND the
  //    Edit/Agent "Research" checkbox both flow through these same events —
  //    see api.stream.smart's onWebSearch/onDoneSources). ──
  const [webSearchLive, setWebSearchLive] = useState<{ searching: boolean; query?: string } | null>(null)
  // availableModels/refreshModels now come from the shared appStore (see
  // note there) so verifying a provider key in SettingsModal updates this
  // picker immediately, without needing a page reload.
  const [modelPickerOpen, setModelPickerOpen] = useState(false)
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const stickToBottomRef = useRef(true)
  const adjustingRef = useRef(false)
  const jumpToBottom = useCallback((el: HTMLElement | null) => {
    if (!el) return
    if (el.scrollHeight - el.scrollTop - el.clientHeight <= 1) return
    adjustingRef.current = true
    el.scrollTop = el.scrollHeight
    adjustingRef.current = false
  }, [])
  // ── Agent Mode toggle (multi-agent task breakdown) ───────────────────────
  // Mode selector: Edit (default) | Ask | Plan | Agent.
  // Read localStorage at send time (not from a closure) so doStream never sees
  // a stale value. State exists only to drive the selector UI.
  const readChatMode = (): ChatMode => {
    try {
      const v = localStorage.getItem('sai_chat_mode')
      if (v === 'edit' || v === 'ask' || v === 'plan' || v === 'agent') return v
      // One-time migration from the legacy Agent Mode toggle.
      if (localStorage.getItem('sai_agent_mode') === '1') return 'agent'
    } catch { /* storage blocked — default below */ }
    return 'edit'
  }
  const [chatMode, setChatMode] = useState<ChatMode>(readChatMode)
  const planTasks = useAppStore(s => s.planTasks)
  const planPhase = useAppStore(s => s.planPhase)
  const planRunId = useAppStore(s => s.planRunId)
  const planMarkdown = useAppStore(s => s.planMarkdown)
  const hasPlan = planPhase !== 'idle' && (planTasks.length > 0 || !!(planMarkdown || '').trim())
  const [planTabHidden, setPlanTabHidden] = useState(false)
  const [chatView, setChatView] = useState<'chat' | 'plan'>('chat')
  const hosted = !!settings?.is_hosted
  const view: 'chat' | 'plan' | 'browser' = browserOpen && !hosted ? 'browser' : chatView
  useEffect(() => {
    if (!activeSessions) return
    try {
      setPlanTabHidden(localStorage.getItem(planTabKey(activeSessions)) === '1')
    } catch { setPlanTabHidden(false) }
    setChatView('chat')
  }, [activeSessions])
  const openPlanTab = () => {
    setPlanTabHidden(false)
    setChatView('plan')
    if (activeSessions) {
      try { localStorage.removeItem(planTabKey(activeSessions)) } catch { /* ignore */ }
    }
  }
  const closePlanTab = () => {
    setPlanTabHidden(true)
    setChatView('chat')
    if (activeSessions) {
      try { localStorage.setItem(planTabKey(activeSessions), '1') } catch { /* ignore */ }
    }
  }
  const [modeMenuOpen, setModeMenuOpen] = useState(false)
  // Dismissible Agent+non-Claude warning banner — resets whenever the mode or
  // architect model changes, so it can't stay hidden after the condition that
  // triggered it changes again.
  const [agentClaudeNoticeDismissed, setAgentClaudeNoticeDismissed] = useState(false)
  const selectChatMode = (m: ChatMode) => {
    setChatMode(m)
    try { localStorage.setItem('sai_chat_mode', m) } catch { /* storage blocked — session-only */ }
  }

  // ── "Research" checkbox (all modes: Edit, Agent, Ask, Plan) ───────────────
  // One-shot, per-message opt-in, sent as `enable_web_research` on the next
  // /smart-stream call only. Claude-only server-side (silently a no-op on
  // GPT/Grok) — hidden below when the current model isn't Claude so the
  // checkbox never implies a capability that won't actually run.
  // FIX (Research checkbox parity): originally Edit/Agent-only; Ask/Plan
  // could only get web search via a global, always-on Settings toggle with
  // no per-message control. The backend (chat.py smart_stream) already wrote
  // this same per-session setting unconditionally regardless of mode, and
  // pipeline.py's run_chat_stream (the Ask/Plan path) now also reads it — so
  // the checkbox now works identically in all four modes.
  // See services/claude_web_search.py for the backend rationale.
  const readWebResearch = (): boolean => {
    try { return localStorage.getItem('sai_web_research_enabled') === '1' } catch { return false }
  }
  const [webResearchEnabled, setWebResearchEnabled] = useState<boolean>(readWebResearch)
  const toggleWebResearch = () => {
    setWebResearchEnabled(prev => {
      const next = !prev
      try { localStorage.setItem('sai_web_research_enabled', next ? '1' : '0') } catch { /* session-only */ }
      clientLog('web_research_checkbox_toggled', { enabled: next, mode: effectiveMode }, activeSessions || '')
      return next
    })
  }

  // ── Offline (Ollama/Qwen) mode gating ──────────────────────────────────
  // Mirror of backend _should_use_ollama: a local "ollama:" model, OR
  // ollama_enabled with no cloud OpenAI key. Offline runs on a 7B local
  // model that can only do plain chat + whole-file rewrite, so we expose
  // just Ask + Edit and hide Plan + Agent. The backend enforces the same
  // guard structurally — this is the honest UI mirror. We never mutate the
  // user's stored preference, so their cloud choice returns when a key is added.
  const isOffline = !!(
    settings?.architect_model?.startsWith('ollama:') ||
    (settings?.ollama_enabled && !settings?.openai_api_key_set)
  )
  const availableModes: ChatMode[] = isOffline ? ['edit', 'ask'] : CHAT_MODES
  const effectiveMode: ChatMode = isOffline
    ? (chatMode === 'agent' ? 'edit' : chatMode === 'plan' ? 'ask' : chatMode)
    : chatMode
  const currentModelProvider = availableModels.find(m => m.id === settings?.architect_model)?.provider
  // Agent mode (multi-agent task pipeline) is Claude-only today (backend gate:
  // `_is_claude = _arch_model.startswith("claude-")` in chat.py). Unlike
  // Ask/Plan, GPT doesn't just lose a feature here — the whole run silently
  // downgrades to a normal single-pass edit instead of multi-agent tasks.
  const agentRequiresClaudeForCurrentModel =
    effectiveMode === 'agent' && currentModelProvider === 'openai'
  // "Research" checkbox — all four modes. Claude uses its own web search.
  // GPT and Grok use OpenAI web search, so they need an OpenAI key. Ask/Plan
  // still also honors the legacy global Settings toggle (OR'd server-side).
  // Hidden offline: the local model never reaches either search path.
  const webResearchAvailable =
    !isOffline &&
    (effectiveMode === 'edit' || effectiveMode === 'agent' ||
     effectiveMode === 'ask' || effectiveMode === 'plan') &&
    (currentModelProvider === 'anthropic' ||
      ((currentModelProvider === 'openai' || currentModelProvider === 'grok') &&
        !!settings?.openai_api_key_set))
  // Re-arm the dismissible banner whenever the condition it warns about
  // changes — a dismissal only applies to the specific mode/model pairing
  // the user saw it for, never silently suppressed going forward.
  useEffect(() => {
    setAgentClaudeNoticeDismissed(false)
  }, [effectiveMode, settings?.architect_model])
  // Ref so doStream (deps: [sessionFiles]) reads the live offline flag with no
  // stale closure and without widening its dependency array.
  const isOfflineRef = useRef(isOffline)
  isOfflineRef.current = isOffline
  // Same stale-closure guard as isOfflineRef — doStream is a useCallback that
  // doesn't list these in its deps, so read the live value via ref, not the
  // closure, exactly like _sendMode above does for isOfflineRef.
  const webResearchAvailableRef = useRef(webResearchAvailable)
  webResearchAvailableRef.current = webResearchAvailable
  const webResearchEnabledRef = useRef(webResearchEnabled)
  webResearchEnabledRef.current = webResearchEnabled
  const qaRetryRef = useRef(false)

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const abortMapRef = useRef<Map<string, AbortController>>(new Map())
  const sentMessageMapRef = useRef<Map<string, string>>(new Map())
  const thinkingTextRef = useRef('')
  const tokenRafRef = useRef(0)
  const thinkingRafRef = useRef(0)
  const pendingStreamRef = useRef<Map<string, string>>(new Map())
  const progressHistoryRef = useRef<string[]>([])
  // Final, de-duplicated web-search sources for the turn just completed —
  // populated by onDoneSources, attached to the persisted message so a
  // reload shows the same citations (backend already saves + reloads them
  // identically — see routers/chat.py get_messages' `_sources` field).
  const webSearchSourcesRef = useRef<Array<{ url: string; title: string; domain: string; page_age?: string | null }>>([])

  const cancelStreamFrames = () => {
    if (tokenRafRef.current) {
      cancelAnimationFrame(tokenRafRef.current)
      tokenRafRef.current = 0
    }
    if (thinkingRafRef.current) {
      cancelAnimationFrame(thinkingRafRef.current)
      thinkingRafRef.current = 0
    }
    pendingStreamRef.current.clear()
  }

  const queueStreamingText = (sid: string, text: string) => {
    pendingStreamRef.current.set(sid, text)
    if (tokenRafRef.current) return
    tokenRafRef.current = requestAnimationFrame(() => {
      tokenRafRef.current = 0
      pendingStreamRef.current.forEach((value, id) => setSessionStreamingMessage(id, value))
      pendingStreamRef.current.clear()
    })
  }

  const thinkingShownRef = useRef('')
  const queueThinkingText = (text: string) => {
    thinkingTextRef.current = text
    if (text.length < thinkingShownRef.current.length) thinkingShownRef.current = ''
    const tick = () => {
      const target = thinkingTextRef.current
      const shown = thinkingShownRef.current
      if (target.length < shown.length || shown.length >= target.length) {
        thinkingShownRef.current = target
        setThinkingText(target)
        thinkingRafRef.current = 0
        return
      }
      const behind = target.length - shown.length
      const take = Math.max(12, Math.ceil(behind / 40))
      const next = target.slice(0, shown.length + take)
      thinkingShownRef.current = next
      setThinkingText(next)
      thinkingRafRef.current = requestAnimationFrame(tick)
    }
    if (thinkingRafRef.current) return
    thinkingRafRef.current = requestAnimationFrame(tick)
  }

  // Manual abort (Escape / Stop button): preserve whatever was streamed so far
  // — including any thinking text — as a real message instead of discarding it.
  // Long-term fix: nothing streamed is ever silently dropped on user-initiated stop.
  const saveAbortedMessage = (sid: string) => {
    const state = useAppStore.getState()
    const entry = state.streamingSessions[sid]
    const accumulated = (entry?.streamingMessage ?? (state.activeSessions === sid ? state.streamingMessage : '')) || ''
    const thinking = thinkingTextRef.current
    const steps = [...progressHistoryRef.current]
    useAppStore.getState().stopToolActivity(sid)
    const _tools = snapshotTools(sid)
    if (accumulated.trim() || thinking.trim() || _tools?.length) {
      addMessage({
        id: Date.now().toString() + '_ai_aborted',
        session_id: sid,
        role: 'assistant',
        content: accumulated.trim(),
        created_at: new Date().toISOString(),
        _thinking: thinking || undefined,
        _steps: steps,
        _tools,
        _aborted: true,
      })
    }
    clearSessionStream(sid)
  }

  const sentMessageRef = useRef<string>('')
  // 'clean' auto-sends the queue. Stop and errors pause it.
  const streamOutcomeRef = useRef<Record<string, 'clean' | 'error' | 'stopped'>>({})
  const pendingImmediateRef = useRef<{ sid: string; text: string } | null>(null)
  const [pasteUndo, setPasteUndo] = useState<PastedBlock | null>(null)
  // v1.4: holds the planned run while the planning stream closes, so the
  // per-task execution queue can start once /smart-stream returns.
  const pendingRunRef = useRef<{ runId: string; tasks: any[]; serverRun?: boolean } | null>(null)
  const draftKey = activeSessions || 'draft'
  const pastedBlocks = useAppStore((s) => s.pastedBySession[draftKey] ?? NO_PASTED)
  const steerQueue = useAppStore((s) => (activeSessions ? s.steerQueues[activeSessions] ?? NO_QUEUE : NO_QUEUE))
  const steerPaused = useAppStore((s) => (activeSessions ? !!s.steerPaused[activeSessions] : false))

  // ── Human-in-the-loop file request ──────────────────────────────────────
  // The agent paused mid-run because it needs a file that isn't in the
  // session and couldn't be auto-fetched. We surface an inline prompt so the
  // user can upload it (run resumes) or skip (run continues without it).
  const [fileRequest, setFileRequest] = useState<{
    sessionId: string
    filename: string
    message: string
    retry?: boolean
    respond: (resp: { filename?: string; content?: string; action?: 'skip' }) => boolean
  } | null>(null)
  const fileRequestInputRef = useRef<HTMLInputElement>(null)
  const [fileRequestBusy, setFileRequestBusy] = useState(false)
  const setAwsApproval = useAppStore(s => s.setAwsApproval)

  // If the stream that owns a pending file-request ends for ANY reason
  // (result / done / error) before the backend ever sends file_needed_cleared
  // — e.g. the WebSocket dropped while paused — the prompt can no longer be
  // answered. Clear it here so the banner never gets stuck forever, and tell
  // the user what happened instead of leaving a dead "Sending…" spinner.
  const clearStaleFileRequest = useCallback((sessionId: string) => {
    setFileRequest(prev => {
      if (!prev || prev.sessionId !== sessionId) return prev
      setFileRequestBusy(false)
      if (useAppStore.getState().activeSessions === sessionId) {
        setError('Connection to the agent was lost while it was waiting for your file. Please resend your message.')
      }
      return null
    })
  }, [])

  // Follow new output while the reader is at the bottom. A real scroll away
  // pauses it. Our own scrollTop write is ignored so growth cannot unpin.
  const showTranscript = messages.length > 0 || isStreaming
  useEffect(() => {
    const el = scrollContainerRef.current
    const column = contentRef.current
    if (!el || !column) return
    const onScroll = () => {
      if (adjustingRef.current) return
      stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 80
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    const observer = new ResizeObserver(() => {
      if (stickToBottomRef.current) jumpToBottom(el)
    })
    observer.observe(column)
    if (stickToBottomRef.current) jumpToBottom(el)
    return () => {
      el.removeEventListener('scroll', onScroll)
      observer.disconnect()
    }
  }, [showTranscript, jumpToBottom])

  // Load session files when session changes
  useEffect(() => {
    stickToBottomRef.current = true
    jumpToBottom(scrollContainerRef.current)
    // Concurrent sessions: no abort on switch — streams continue in background
    setResumableRun(null)  // stale banner never survives a session switch
    setCreditPause(null)
    if (creditPausePollRef.current) {
      clearInterval(creditPausePollRef.current)
      creditPausePollRef.current = null
    }
    // Reset local display state so stale flags from the previous session don't
    // bleed into the new one (e.g. isCompacting disabling input permanently)
    setIsThinking(false)
    setIsCompacting(false)
    cancelStreamFrames()
    setThinkingText('')
    setStreamPhase(0)
    thinkingTextRef.current = ''
    webSearchSourcesRef.current = []
    setWebSearchLive(null)
    setIsBuildingEdit(false)
    setProgressHistory([])
    progressHistoryRef.current = []
    if (activeSessions) {
      api.sessionFiles.list(activeSessions)
        .then(files => setSessionFiles(files))
        .catch(() => {})
      // Rehydrate any active Anthropic credit-pause for this session.
      api.chat.getCreditPause(activeSessions)
        .then((resp) => {
          if (!resp?.active || !resp.pause?.pause_id) return
          if (useAppStore.getState().activeSessions !== activeSessions) return
          setCreditPause({
            sid: activeSessions,
            pauseId: resp.pause.pause_id,
            remainingCount: resp.pause.remaining_count || 0,
            completedEditCount: resp.pause.completed_edit_count || 0,
            heldWriteCount: resp.pause.held_write_count || 0,
            message: resp.message || resp.pause.message || 'Anthropic credits exhausted — progress saved.',
            creditsOk: !!resp.credits_ok,
            probing: false,
          })
        })
        .catch(() => {})
      // Reconcile the agentic task list: only show tasks for ACTIVE runs.
      // Completed runs are historical — their results are already in the chat
      // as message cards. Repopulating them would keep the Executor panel
      // permanently visible, blocking natural chat flow.
      clearAgentTasks()
      api.tasks.list(activeSessions)
        .then((rows: any[]) => {
          if (!Array.isArray(rows) || rows.length === 0) return
          // Plan steps live in the Plan tab and build through /plans/implement.
          // Showing them here duplicated the checklist and offered a Resume
          // that drives the agent queue instead of the plan build.
          const agentRows = rows.filter(r => (r.source || '') !== 'plan')
          if (agentRows.length === 0) return
          const latestRun = agentRows[0]?.run_id
          const forRun = agentRows.filter(r => r.run_id === latestRun)
          const TERMINAL = ['done', 'blocked', 'cancelled', 'error']
          const allTerminal = forRun.every(r => TERMINAL.includes(r.status))
          // Skip — completed runs don't need the mission control panel.
          if (allTerminal) return
          setTaskRunId(latestRun || null)
          setAgentTasks(forRun
            .slice()
            .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
            .map(r => ({
              id: r.id, seq: r.seq, title: r.title, detail: r.detail,
              kind: r.kind || 'code',
              status: r.status, qa_score: r.qa_score ?? null, verdict: r.verdict ?? null,
              run_id: r.run_id, progress: r.result_summary ?? undefined,
            })))
          // Resume detection: pending tasks with nothing running means the
          // run was interrupted (tab closed / refreshed mid-run). Offer a
          // one-click Resume instead of leaving the tasks stranded forever.
          const pendingTasks = forRun
            .filter(r => r.status === 'pending')
            .slice()
            .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
            .map(r => ({ id: r.id, seq: r.seq, title: r.title }))
          const anyRunning = forRun.some(r => r.status === 'running')
          if (pendingTasks.length > 0 && !anyRunning && latestRun) {
            setResumableRun({ sid: activeSessions, runId: latestRun, tasks: pendingTasks })
          }
        })
        .catch(() => {})
    } else {
      setSessionFiles([])
      clearAgentTasks()
    }
  }, [activeSessions, jumpToBottom])

  // Poll Anthropic until credits restore; only then enable the Resume button.
  useEffect(() => {
    if (creditPausePollRef.current) {
      clearInterval(creditPausePollRef.current)
      creditPausePollRef.current = null
    }
    if (!creditPause || creditPause.creditsOk) return
    const pauseId = creditPause.pauseId
    const sid = creditPause.sid
    const tick = () => {
      setCreditPause(prev => (prev && prev.pauseId === pauseId ? { ...prev, probing: true } : prev))
      api.chat.probeCreditPause(pauseId)
        .then((resp) => {
          if (useAppStore.getState().activeSessions !== sid) return
          setCreditPause(prev => {
            if (!prev || prev.pauseId !== pauseId) return prev
            return { ...prev, creditsOk: !!resp.credits_ok, probing: false }
          })
        })
        .catch(() => {
          setCreditPause(prev => (prev && prev.pauseId === pauseId ? { ...prev, probing: false } : prev))
        })
    }
    tick()
    creditPausePollRef.current = setInterval(tick, 15000)
    return () => {
      if (creditPausePollRef.current) {
        clearInterval(creditPausePollRef.current)
        creditPausePollRef.current = null
      }
    }
  }, [creditPause?.pauseId, creditPause?.creditsOk, creditPause?.sid])

  // Keyboard shortcuts
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') { e.preventDefault(); textareaRef.current?.focus() }
      if ((e.ctrlKey || e.metaKey) && e.key === 'n') { e.preventDefault(); newChat() }
      if ((e.ctrlKey || e.metaKey) && e.key === 'p') { e.preventDefault(); fileInputRef.current?.click() }
      if (e.key === 'Escape' && isStreaming) {
        const sid = useAppStore.getState().activeSessions
        if (sid) {
          streamOutcomeRef.current[sid] = 'stopped'
          useAppStore.getState().setSteerPaused(sid, true)
          abortMapRef.current.get(sid)?.abort(); abortMapRef.current.delete(sid); saveAbortedMessage(sid)
        }
        else { setIsStreaming(false); setStreamingMessage(''); setStreamProgress('') }
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [isStreaming])

  // Load available models for inline model picker (shared store — see
  // stores/appStore.ts refreshModels)
  useEffect(() => {
    clientLog('chat_panel_models_load_started', {})
    refreshModels()
  }, [settings?.ollama_enabled])

  const stopStream = (sessionId?: string) => {
    cancelStreamFrames()
    const sid = sessionId || useAppStore.getState().activeSessions
    if (sid) clearSessionStream(sid)
    else { setIsStreaming(false); setStreamingMessage(''); setStreamProgress('') }
  }

  // ── v1.4 per-task execution queue ─────────────────────────────────────
  // Hoisted to component scope so BOTH a freshly planned run (doStream) and
  // a resumed interrupted run (resumeInterruptedRun) can drive it.
  // /smart-stream ends right after planning. We then run each task in its
  // own short-lived SSE stream, sequentially, so no single connection can
  // hit the proxy/process timeout that previously killed long runs.

  const addTaskResultCard = (sid: string, result: any, taskId?: string) => {
    const naturalText = (result.natural_text || '')
      .replace(/<new_file>[\s\S]*?<\/new_file>/g, '')
      .replace(/<new_file>[\s\S]*$/, '')
      .trim()
    addMessage({
      id: Date.now().toString() + '_task_' + Math.random().toString(36).slice(2, 7),
      session_id: sid,
      role: 'assistant',
      message_type: naturalText ? 'natural_result' : 'surgical_result',
      surgical_data: JSON.stringify(result),
      content: naturalText,
      created_at: new Date().toISOString(),
      _model: result._model || 'N/A',
      _tools: taskId ? snapshotTaskTools(sid, taskId) : undefined,
    })
    api.sessionFiles.list(sid).then(setSessionFiles).catch(() => {})
  }

  const handleTaskEvent = (event: any) => {
    switch (event.type) {
      case 'task_start':
        updateAgentTask(event.id, { status: 'running', progress: undefined }); break
      case 'task_progress':
        updateAgentTask(event.id, { progress: event.content }); break
      case 'task_thinking': {
        const st = useAppStore.getState()
        const existing = st.agentTasks.find(t => t.id === event.id)?.thinking || ''
        updateAgentTask(event.id, { thinking: existing + (event.content || '') }); break
      }
      case 'task_done':
        updateAgentTask(event.id, { status: 'done', qa_score: event.qa_score, verdict: event.verdict }); break
      case 'task_blocked':
        updateAgentTask(event.id, { status: 'blocked', qa_score: event.qa_score, verdict: event.verdict }); break
      case 'task_cancelled':
        updateAgentTask(event.id, { status: 'cancelled' }); break
      case 'task_skipped':
        updateAgentTask(event.task_id || event.id, {
          status: event.status || 'blocked',
          progress: event.reason || 'This step was skipped',
        }); break
      case 'tasks_complete':
        setAgentPhase('complete'); break
    }
  }

  const finishTaskRun = (sid: string, onFinish?: () => void, failed = false) => {
    if (failed && streamOutcomeRef.current[sid] !== 'stopped') {
      streamOutcomeRef.current[sid] = 'error'
      useAppStore.getState().setSteerPaused(sid, true)
    }
    clearSessionStream(sid)
    if (useAppStore.getState().activeSessions === sid) {
      setIsBuildingEdit(false)
      setAgentPhase('complete')
    }
    if (onFinish) onFinish()
    else api.chat.getSessions().then(setSessions).catch(() => {})
    api.sessionFiles.list(sid).then(setSessionFiles).catch(() => {})
  }

  const runTaskQueue = (sid: string, runId: string, tasks: any[], onFinish?: () => void) => {
    let idx = 0
    const runNext = () => {
      if (idx >= tasks.length) {
        finishTaskRun(sid, onFinish); return
      }
      const t = tasks[idx++]
      // True once this task's stream delivered a terminal event
      // (task_done / task_blocked / task_cancelled). If the stream closes
      // without one, the connection dropped mid-task and we must reconcile
      // the real status from the DB instead of stalling the queue.
      let sawTerminal = false
      let streamErr = ''
      const reconcileOnClose = () => {
        if (sawTerminal) return  // normal close after task_done — already advanced
        api.tasks.list(sid, runId)
          .then((rows: any[]) => {
            const row: any = (rows || []).find((r: any) => r.id === t.id)
            const status = row?.status
            if (status === 'done') {
              updateAgentTask(t.id, { status: 'done', qa_score: row.qa_score, verdict: row.verdict })
              // Disconnect safety net recovered Apply cards into the DB after
              // the stream died — do not race into the next agent task before
              // the user can see/apply them. Refresh history + offer Resume
              // for remaining pending work.
              if (row.verdict === 'interrupted_recovered') {
                api.chat.getMessages(sid).then(saved => {
                  if (useAppStore.getState().activeSessions === sid && saved?.length) {
                    setMessages(saved)
                  }
                }).catch(() => {})
                const remaining = tasks.slice(idx) // current task already done
                if (remaining.length > 0) {
                  setResumableRun({ sid, runId, tasks: remaining })
                }
                setError(
                  streamErr
                  || 'Connection dropped mid-task. Recovered edits are ready to review — apply them, then Resume remaining tasks.',
                )
                finishTaskRun(sid, onFinish, true)
                return
              }
              // Backend finished the task but the task_done event was lost
              // in transit — record it and keep the queue moving.
              runNext()
            } else if (status === 'blocked' || status === 'cancelled') {
              updateAgentTask(t.id, { status, qa_score: row?.qa_score, verdict: row?.verdict })
              finishTaskRun(sid, onFinish, true)
            } else if (status === 'pending') {
              // The backend disconnect guard reset the orphaned task after
              // the drop — pause the run and offer a one-click Resume.
              updateAgentTask(t.id, { status: 'pending', progress: undefined })
              setResumableRun({ sid, runId, tasks: tasks.slice(idx - 1) })
              setError(streamErr || 'Connection dropped mid-task. The run is paused — click Resume to continue.')
              finishTaskRun(sid, onFinish, true)
            } else {
              // running / unknown — we cannot safely continue.
              setError(streamErr || 'Connection dropped mid-task. Task status is unresolved — reopen the session to check progress.')
              finishTaskRun(sid, onFinish, true)
            }
          })
          .catch(() => {
            setError(streamErr || 'Connection dropped and task status could not be verified.')
            finishTaskRun(sid, onFinish, true)
          })
      }
      const ctrl = api.stream.executeTask(
        { session_id: sid, run_id: runId, task_id: t.id },
        (progress) => { setSessionStreamProgress(sid, progress) },
        (result) => addTaskResultCard(sid, result, t.id),
        reconcileOnClose,  // per-task stream closed
        (err) => { streamErr = err },  // defer: reconcileOnClose decides the outcome
        (event) => {
          if (event.type === 'task_done' || event.type === 'task_blocked' || event.type === 'task_cancelled' || event.type === 'task_skipped') {
            sawTerminal = true
          }
          handleTaskEvent(event)
          if (event.type === 'task_done' || event.type === 'task_skipped') runNext()
          else if (event.type === 'task_blocked' || event.type === 'task_cancelled') {
            // Credit pause leaves siblings pending — surface Resume for them
            // mid-session (session reload already detects pending, but the
            // user stays on this screen after the credit banner appears).
            if (event.type === 'task_blocked' && event.verdict === 'credit_paused') {
              const remaining = tasks.slice(idx)
              if (remaining.length > 0) {
                setResumableRun({ sid, runId, tasks: remaining })
              }
            }
            finishTaskRun(sid, onFinish, true)
          }
        },
        // Mid-task Anthropic credit pause — same banner as single-pass smart().
        (info) => {
          if (!info?.pause_id) return
          if (useAppStore.getState().activeSessions !== sid) return
          setCreditPause({
            sid,
            pauseId: info.pause_id,
            remainingCount: info.remaining_count || 0,
            completedEditCount: info.completed_edit_count || 0,
            heldWriteCount: info.held_write_count || 0,
            message: info.message || 'Anthropic credits exhausted — progress saved.',
            creditsOk: false,
            probing: false,
          })
        },
        (event) => { useAppStore.getState().applySteerFrame(sid, event) },
        (ev) => { useAppStore.getState().applyToolActivity(sid, ev) },
      )
      abortMapRef.current.set(sid, ctrl)
    }
    runNext()
  }

  // Restart an interrupted run: re-drives the queue over its remaining
  // pending tasks. The backend idempotency guard makes this safe — a task
  // that is not "pending" can never be re-executed.
  const resumeInterruptedRun = () => {
    if (!resumableRun || isStreaming) return
    if (useAppStore.getState().activeSessions !== resumableRun.sid) { setResumableRun(null); return }
    const { sid, runId, tasks } = resumableRun
    setResumableRun(null)
    setError(null)
    setSessionStreaming(sid, true)
    if (useAppStore.getState().activeSessions === sid) setAgentPhase('executing')
    // Server runner (when enabled) also handles resume — /runs/start simply
    // executes whatever is still pending. Non-ok → client queue, as always.
    startServerRun(sid, runId, tasks)
  }

  const dismissCreditPause = () => {
    if (!creditPause) return
    const { pauseId } = creditPause
    api.chat.dismissCreditPause(pauseId).catch(() => {})
    setCreditPause(null)
  }

  const resumeCreditPause = () => {
    if (!creditPause || isStreaming || !creditPause.creditsOk) return
    const { sid, pauseId } = creditPause
    if (useAppStore.getState().activeSessions !== sid) { setCreditPause(null); return }
    setError(null)
    setSessionStreaming(sid, true)
    useAppStore.getState().beginToolActivity(sid)
    setSessionStreamProgress(sid, 'Resuming saved edits…')
    cancelStreamFrames()
    setSessionStreamingMessage(sid, '')
    setProgressHistory(['Resuming saved edits…'])
    progressHistoryRef.current = ['Resuming saved edits…']
    setThinkingText('')
    thinkingTextRef.current = ''
    setIsThinking(false)
    let gotResult = false
    let accumulated = ''
    const ctrl = api.chat.resumeCreditPause(
      pauseId,
      (msg) => {
        if (useAppStore.getState().activeSessions !== sid) return
        setSessionStreamProgress(sid, msg)
        setProgressHistory(prev => {
          const next = prev[prev.length - 1] === msg ? prev : [...prev, msg]
          progressHistoryRef.current = next
          return next
        })
      },
      (token) => {
        if (useAppStore.getState().activeSessions !== sid) return
        accumulated += token
        queueStreamingText(sid, accumulated)
      },
      (result) => {
        gotResult = true
        if (result?.credit_paused) {
          setCreditPause(prev => prev ? { ...prev, creditsOk: false } : prev)
          return
        }
        const naturalText = (result.natural_text || '')
          .replace(/<new_file>[\s\S]*?<\/new_file>/g, '')
          .replace(/<new_file>[\s\S]*$/, '')
          .trim()
        const _tools = snapshotTools(sid)
        addMessage({
          id: Date.now().toString() + '_credit_resume',
          session_id: sid,
          role: 'assistant',
          message_type: naturalText ? 'natural_result' : 'surgical_result',
          surgical_data: JSON.stringify(result),
          content: naturalText,
          created_at: new Date().toISOString(),
          _model: result._model || 'N/A',
          _tools,
        } as any)
        api.sessionFiles.list(sid).then(setSessionFiles).catch(() => {})
        setCreditPause(null)
      },
      (_full, _model) => {
        cancelStreamFrames()
        clearSessionStream(sid)
        if (!gotResult) {
          api.chat.getMessages(sid).then(saved => {
            if (useAppStore.getState().activeSessions === sid && saved?.length) setMessages(saved)
          }).catch(() => {})
        }
        abortMapRef.current.delete(sid)
      },
      (err) => {
        cancelStreamFrames()
        if (useAppStore.getState().activeSessions === sid) setError(err)
        clearSessionStream(sid)
        abortMapRef.current.delete(sid)
      },
      (info) => {
        if (!info?.pause_id) return
        setCreditPause({
          sid,
          pauseId: info.pause_id,
          remainingCount: info.remaining_count || 0,
          completedEditCount: info.completed_edit_count || 0,
          heldWriteCount: info.held_write_count || 0,
          message: info.message || 'Anthropic credits exhausted — progress saved.',
          creditsOk: false,
          probing: false,
        })
      },
      (ev) => { useAppStore.getState().applyToolActivity(sid, ev) },
    )
    abortMapRef.current.set(sid, ctrl)
  }

  // ── v2.0 server-side task runner ──────────────────────────────────────
  // When the backend plans a run with server_run=true, execution is handed
  // to POST /runs/start and the backend supervisor drives every task (the
  // tab can even close — the run keeps going). This tab stays a pure
  // observer: useTaskPolling reconciles task state every 2.5s, and the
  // watcher below finishes the run + reloads persisted result cards once
  // every task reaches a terminal state. Any start failure falls back to
  // the browser-driven queue, so the feature can never strand a run.
  const [serverRun, setServerRun] = useState<{ sid: string; runId: string; onFinish?: () => void } | null>(null)

  const startServerRun = (sid: string, runId: string, tasks: any[], onFinish?: () => void) => {
    api.runs.start(sid, runId)
      .then((resp: any) => {
        if (resp?.ok) {
          setAgentPhase('executing')
          setServerRun({ sid, runId, onFinish })
        } else if (!shouldQueueAfterStart(resp)) {
          const phase = useAppStore.getState().planPhase
          const planned = useAppStore.getState().planTasks
          const stuck = planned.find(t => t.status === 'blocked' || (t.status === 'pending' && t.result_summary))
          if (phase === 'blocked' || stuck) {
            setError(stuck?.result_summary || 'Those steps still need work. Use Retry remaining on the plan.')
          }
          finishTaskRun(sid, onFinish, Boolean(stuck))
        } else {
          // Disabled / already running / error — the client queue always works.
          runTaskQueue(sid, runId, tasks, onFinish)
        }
      })
      .catch(() => {
        runTaskQueue(sid, runId, tasks, onFinish)
      })
  }

  useEffect(() => {
    if (!serverRun) return
    if (agentTasks.length === 0) return
    const TERMINAL = ['done', 'blocked', 'cancelled', 'error']
    if (!agentTasks.every(t => TERMINAL.includes(t.status))) return
    // Every task is terminal — the server run is over. Reload the persisted
    // messages so the result cards + run summary note appear, then tear down.
    const { sid, onFinish } = serverRun
    setServerRun(null)
    api.chat.getMessages(sid)
      .then((saved: any[]) => {
        if (useAppStore.getState().activeSessions === sid && saved?.length) setMessages(saved)
      })
      .catch(() => {})
    finishTaskRun(sid, onFinish, agentTasks.some(t => t.status !== 'done'))
  }, [agentTasks, serverRun])

  // ── Core stream launcher — shared by handleSend and injection restart ─────
  const doStream = useCallback((
    sessionId: string,
    messageText: string,
    isFirst: boolean,
    autoRename: () => void,
  ) => {
    streamOutcomeRef.current[sessionId] = 'clean'
    // Any send (answers card, typed reply, retry) supersedes an open question card.
    useAppStore.getState().clearPendingPlanQuestions()
    let accumulated = ''
    let gotResult = false
    let streamModel = ''

    // Resolve the outgoing mode fresh from storage, then degrade to the
    // offline set (Edit/Ask) when on a local model so Qwen is never asked to
    // Plan/Agent. Backend applies the same guard structurally as a backstop.
    const _rawMode = readChatMode()
    const _sendMode: ChatMode = isOfflineRef.current
      ? (_rawMode === 'agent' ? 'edit' : _rawMode === 'plan' ? 'ask' : _rawMode)
      : _rawMode

    // "Research before editing" only applies (and is only ever shown) for
    // Edit/Agent mode on Claude — see webResearchAvailable. Read fresh here
    // (not the closure) so the very next send reflects the current toggle.
    // Round7: Retry-with-QA builds "QA failed for …" and was re-sent with
    // Research still on → dummy web searches + no_edits. Force Research off
    // for that override path (and for a pasted QA report with the same prefix).
    const _isQaRetry = qaRetryRef.current || /^\s*QA failed for\b/i.test(messageText)
    qaRetryRef.current = false
    const _sendWebResearch = !_isQaRetry
      && webResearchAvailableRef.current
      && webResearchEnabledRef.current
    if (_isQaRetry) {
      clientLog('qa_retry_research_forced_off', {
        researchWasEnabled: !!(webResearchAvailableRef.current && webResearchEnabledRef.current),
        length: messageText.length,
      }, sessionId)
    }
    const ctrl = api.stream.smart(
      { session_id: sessionId, message: messageText, file_ids: sessionFiles.map(f => f.id), mode: _sendMode, force_tasks: _sendMode === 'agent', enable_web_research: _sendWebResearch, qa_retry: _isQaRetry },
      (progress) => {
        setSessionStreamProgress(sessionId, progress)
        if (useAppStore.getState().activeSessions !== sessionId) return
        setProgressHistory(prev => {
          if (prev[prev.length - 1] !== progress) {
            const next = [...prev, progress]
            progressHistoryRef.current = next
            return next
          }
          return prev
        })
      },
      (token) => { accumulated += token; queueStreamingText(sessionId, accumulated) },
      (result) => {
        clearStaleFileRequest(sessionId)
        // Diff-first ships the edit before the check finishes. Saving that
        // frame ends the turn, so the card keeps "Low 0/10" and "still
        // running" after the real 9/10 verdict arrives.
        if (result?.qa_status === 'pending') {
          setProvisionalEdit(sessionId, result)
          return
        }
        setProvisionalEdit(sessionId, null)
        gotResult = true
        if (result._model) streamModel = result._model
        const _thinking = thinkingTextRef.current
        const _steps = [...progressHistoryRef.current]
        const _tools = snapshotTools(sessionId)
        const naturalText = (result.natural_text || accumulated)
          .replace(/<new_file>[\s\S]*?<\/new_file>/g, '')
          .replace(/<new_file>[\s\S]*$/, '')
          .trim()

        cancelStreamFrames()
        clearSessionStream(sessionId)
        if (useAppStore.getState().activeSessions === sessionId) setIsBuildingEdit(false)

        if (naturalText.trim()) {
          addMessage({
            id: Date.now().toString() + '_ai',
            session_id: sessionId,
            role: 'assistant',
            message_type: 'natural_result',
            surgical_data: JSON.stringify(result),
            content: naturalText.trim(),
            created_at: new Date().toISOString(),
            _thinking,
            _steps,
            _tools,
            _model: streamModel || 'N/A',
          })
        } else {
          addMessage({
            id: Date.now().toString() + '_ai',
            session_id: sessionId,
            role: 'assistant',
            message_type: 'surgical_result',
            surgical_data: JSON.stringify(result),
            content: '',
            created_at: new Date().toISOString(),
            _thinking,
            _steps,
            _tools,
            _model: streamModel || 'N/A',
          })
        }
        if (isFirst) autoRename()
        else api.chat.getSessions().then(setSessions).catch(() => {})
        api.sessionFiles.list(sessionId).then(setSessionFiles).catch(() => {})
      },
      (fullText: string, model?: string) => {
        clearStaleFileRequest(sessionId)
        if (model) streamModel = model
        // Planning stream closed — if a task run was planned, start executing
        // tasks one at a time (each in its own SSE stream) instead of the
        // single-pass teardown below.
        if (pendingRunRef.current) {
          const run = pendingRunRef.current
          pendingRunRef.current = null
          const onRunFinish = () => {
            if (isFirst) autoRename()
            else api.chat.getSessions().then(setSessions).catch(() => {})
          }
          if (run.serverRun) startServerRun(sessionId, run.runId, run.tasks, onRunFinish)
          else runTaskQueue(sessionId, run.runId, run.tasks, onRunFinish)
          return
        }
        if (gotResult) return
        // Planning was started but fell back to single_pass (< 2 tasks) —
        // reset the mission-control panel so the Architect card disappears.
        if (useAppStore.getState().activeSessions === sessionId) clearAgentTasks()
        const _thinking = thinkingTextRef.current
        const _steps = [...progressHistoryRef.current]
        const _tools = snapshotTools(sessionId)
        cancelStreamFrames()
        clearSessionStream(sessionId)
        if (useAppStore.getState().activeSessions === sessionId) setIsBuildingEdit(false)
        const _sources = webSearchSourcesRef.current.length ? [...webSearchSourcesRef.current] : undefined
        setWebSearchLive(null)
        if (_sources) clientLog('web_search_sources_attached_to_message', { sourceCount: _sources.length }, sessionId)
        if (fullText.trim() || _tools?.length) {
          addMessage({
            id: Date.now().toString() + '_ai',
            session_id: sessionId,
            role: 'assistant',
            content: fullText,
            created_at: new Date().toISOString(),
            _thinking,
            _steps,
            _tools,
            _model: streamModel || 'N/A',
            _sources,
          } as any)
        } else if (streamOutcomeRef.current[sessionId] !== 'stopped') {
          addMessage({
            id: Date.now().toString() + '_dropped',
            session_id: sessionId,
            role: 'assistant',
            message_type: 'dropped_stream',
            content: 'The connection dropped before SurgicalAI answered.',
            created_at: new Date().toISOString(),
            _retryText: sentMessageMapRef.current.get(sessionId) || '',
          } as any)
        }
        if (isFirst) autoRename()
        else api.chat.getSessions().then(setSessions).catch(() => {})
        api.sessionFiles.list(sessionId).then(setSessionFiles).catch(() => {})
      },
      (err) => {
        if (streamOutcomeRef.current[sessionId] !== 'stopped') {
          streamOutcomeRef.current[sessionId] = 'error'
          useAppStore.getState().setSteerPaused(sessionId, true)
        }
        clearStaleFileRequest(sessionId)
        useAppStore.getState().stopToolActivity(sessionId)
        const _tools = snapshotTools(sessionId)
        if ((accumulated.trim() || thinkingTextRef.current.trim() || _tools?.length) && !gotResult) {
          addMessage({
            id: Date.now().toString() + '_ai_err',
            session_id: sessionId,
            role: 'assistant',
            content: accumulated.trim(),
            created_at: new Date().toISOString(),
            _thinking: thinkingTextRef.current || undefined,
            _steps: [...progressHistoryRef.current],
            _tools,
            _model: streamModel || 'N/A',
            _sources: webSearchSourcesRef.current.length ? [...webSearchSourcesRef.current] : undefined,
          } as any)
          gotResult = true
        }
        setWebSearchLive(null)
        if (useAppStore.getState().activeSessions === sessionId) setError(err)
        cancelStreamFrames()
        clearSessionStream(sessionId)
        if (useAppStore.getState().activeSessions === sessionId) setIsBuildingEdit(false)
        setTimeout(async () => {
          try {
            if (useAppStore.getState().activeSessions !== sessionId) return
            const saved = await api.chat.getMessages(sessionId)
            if (saved?.length) setMessages(saved)
          } catch {}
        }, 3000)
      },
      // onThinking — injection point: when thinking ends and injection is queued, restart
      //
      // NOTE: the backend fires thinking_start/thinking_end multiple times within a
      // single operation (one pair per correction round / retry / phase). We must NOT
      // wipe accumulated thinking on every 'start' — only a brand-new user message
      // resets thinkingTextRef (see the three explicit resets at message-send time).
      // Here we just append a separator so every round's thinking survives to the
      // final saved message instead of only the last round's.
      (thinkToken, phase) => {
        if (useAppStore.getState().activeSessions !== sessionId) return
        if (phase === 'start') {
          setIsThinking(true)
          if (thinkingTextRef.current) {
            queueThinkingText(thinkingTextRef.current + '\n\n---\n\n')
          }
        } else if (phase === 'delta') {
          queueThinkingText(thinkingTextRef.current + thinkToken)
        } else if (phase === 'end') {
          setIsThinking(false)
        }
      },
      // onCompacting — the persisted __COMPACTION_EVENT__ row (see backend
      // _compact_session) is what will actually reload from the server on
      // next getMessages() call; this optimistic insert just renders the
      // same shape immediately so the user doesn't have to refresh to see it.
      (phase, info) => {
        if (useAppStore.getState().activeSessions !== sessionId) return
        if (phase === 'start') {
          setIsCompacting(true)
        } else {
          setIsCompacting(false)
          addMessage({
            id: Date.now().toString() + '_compact',
            session_id: sessionId,
            role: 'system' as any,
            message_type: 'compact_marker',
            content: '',
            compact_summary: info?.summary || '',
            compact_count: info?.compacted_count || 0,
            created_at: new Date().toISOString(),
          } as any)
        }
      },
      // onEditStart
      () => { setIsBuildingEdit(true) },
      // onEditEnd
      () => { setIsBuildingEdit(false) },
      // onTask
      (event) => {
        switch (event.type) {
          case 'planning_started':
            setAgentPhase('planning')
            break
          case 'task_plan':
            setAgentPhase('executing')
            setTaskRunId(event.run_id)
            setTaskPreamble(event.preamble || '')
            setAgentTasks((event.tasks || []).map((t: any) => ({
              id: t.id, seq: t.seq, title: t.title, detail: t.detail,
              kind: t.kind || 'code',
              status: t.status || 'pending', qa_score: null, verdict: null,
              run_id: event.run_id,
            })))
            // Stash the plan; the queue starts once the planning stream closes.
            pendingRunRef.current = { runId: event.run_id, tasks: event.tasks || [], serverRun: !!event.server_run }
            break
          case 'task_start':
            updateAgentTask(event.id, { status: 'running', progress: undefined })
            break
          case 'task_progress':
            updateAgentTask(event.id, { progress: event.content })
            break
          case 'task_done':
            updateAgentTask(event.id, { status: 'done', qa_score: event.qa_score, verdict: event.verdict })
            break
          case 'task_blocked':
            updateAgentTask(event.id, { status: 'blocked', qa_score: event.qa_score, verdict: event.verdict })
            break
          case 'task_cancelled':
            updateAgentTask(event.id, { status: 'cancelled' })
            break
          case 'tasks_complete':
            setAgentPhase('complete')
            break
        }
      },
      // onFileNeeded — agent paused; it needs a file not in the session.
      (info, respond) => {
        // If the user isn't looking at this session, auto-skip so the run
        // never hangs on a prompt nobody can see.
        if (useAppStore.getState().activeSessions !== sessionId) {
          respond({ action: 'skip' })
          return
        }
        setFileRequestBusy(false)
        setFileRequest({ sessionId, filename: info.filename, message: info.message, retry: info.retry, respond })
      },
      // onFileCleared — prompt resolved (provided / skipped / timed out).
      (_filename) => {
        setFileRequest(null)
        setFileRequestBusy(false)
      },
      // onWebSearch — Claude's native web-search tool firing mid-turn (Ask/Plan's
      // global toggle or Edit/Agent's "Research" checkbox — same events either
      // way). Drives the live "Searching the web…" pill in StreamingBubble.
      (event) => {
        const _e = event as { phase: string; query?: string; results?: unknown[] }
        clientLog('web_search_event', { phase: _e.phase, query: _e.query, resultCount: _e.results?.length }, sessionId)
        if (useAppStore.getState().activeSessions !== sessionId) return
        if (event.phase === 'start') setWebSearchLive({ searching: true })
        else if (event.phase === 'query') setWebSearchLive({ searching: true, query: event.query })
        else if (event.phase === 'results') setWebSearchLive({ searching: false })
      },
      // onDoneSources — final, de-duplicated citation list for this turn.
      // Stashed in a ref (not state) so it's available synchronously at the
      // onDone finalize step just below, without an extra render race.
      (sources) => {
        webSearchSourcesRef.current = sources
        clientLog('web_search_done_sources', { sourceCount: sources?.length || 0 }, sessionId)
      },
      // onCreditPaused — Anthropic balance hit zero mid plan_execute; work saved.
      (info) => {
        if (useAppStore.getState().activeSessions !== sessionId) return
        const pauseId = info?.pause_id
        if (!pauseId) return
        setCreditPause({
          sid: sessionId,
          pauseId,
          remainingCount: info.remaining_count || 0,
          completedEditCount: info.completed_edit_count || 0,
          heldWriteCount: info.held_write_count || 0,
          message: info.message || 'Anthropic credits exhausted — progress saved.',
          creditsOk: false,
          probing: false,
        })
      },
      // onPlan — Chat Plan tracker. Must NOT go through onTask / pendingRunRef.
      (event) => {
        if (useAppStore.getState().activeSessions !== sessionId) return
        applyPlanEvent(event)
        handleBuildEvent(sessionId, event)
        if (event?.type === 'plan_unchanged' && event.reason === 'invalid_json') {
          toast.error('Plan not updated', 'The model did not emit a valid implementation_plan. Previous checklist kept.')
        }
        if (event?.type === 'plan_missing') {
          toast.error('No plan checklist', 'The model did not emit a valid implementation_plan. Stay in Plan and ask again.')
        }
      },
      (event) => {
        useAppStore.getState().pushAwsTerminalLine({
          sessionId,
          command: event?.command || 'aws',
          stdout: event?.stdout || '',
          stderr: event?.stderr || '',
          exit_code: event?.exit_code ?? 1,
          level: event?.level,
          title: event?.title,
          target: event?.target,
          files: event?.files,
        })
      },
      (command, reply, meta) => {
        setAwsApproval({
          sessionId,
          command,
          reply,
          level: meta?.level,
          title: meta?.title,
          target: meta?.target,
        })
      },
      (event, reply) => {
        if (event?.session_id && event.session_id !== sessionId) return
        if (useAppStore.getState().activeSessions !== sessionId) return
        const bundle = event?.bundle
        if (!bundle || typeof bundle !== 'object') {
          reply({ status: 'unreachable', proposed_runs: [] })
          return
        }
        useAppStore.getState().setPreviewCheck({
          sessionId,
          checkId: event.check_id,
          entry: event.entry,
          bundle: bundle as any,
          baselineBundle: (event.baseline_bundle as any) || null,
          unresolved: event.unresolved || [],
          reply,
        })
      },
      (ev) => {
        useAppStore.getState().applyLiveEdit(sessionId, ev)
      },
      (info, reply) => {
        useAppStore.getState().setMcpApproval({
          sessionId,
          server: info.server,
          serverName: info.server_name,
          tool: info.tool,
          arguments: info.arguments || {},
          reply,
        })
      },
      (event) => {
        useAppStore.getState().pushMcpCall({
          sessionId,
          server: event?.server || '',
          tool: event?.tool || '',
          ok: !!event?.ok,
          error: event?.error || '',
          text: event?.text || '',
        })
      },
      (event) => {
        useAppStore.getState().applySteerFrame(sessionId, event)
      },
      (event) => {
        useAppStore.getState().pushGitTerminalLine({
          sessionId,
          command: event?.command || 'git',
          stdout: event?.stdout || '',
          stderr: event?.stderr || '',
          exit_code: event?.exit_code ?? 1,
          level: event?.level,
          title: event?.title,
          target: event?.target,
          summary: event?.summary,
        })
        refreshRepoBranch(sessionId)
      },
      (command, reply, meta) => {
        useAppStore.getState().clearGitRun(sessionId)
        useAppStore.getState().setGitApproval({
          sessionId,
          command,
          reply,
          level: meta?.level,
          title: meta?.title,
          target: meta?.target,
          summary: meta?.summary,
        })
      },
      (event) => {
        useAppStore.getState().pushGitStep({
          sessionId,
          name: event?.name || 'step',
          ok: !!event?.ok,
          detail: event?.detail || '',
        })
      },
      (event) => {
        const steps = (event?.steps || []).map(step => ({
          sessionId,
          name: step?.name || 'step',
          ok: !!step?.ok,
          detail: step?.detail || '',
        }))
        if (steps.length) {
          useAppStore.setState((s) => ({
            gitSteps: [...s.gitSteps.filter(step => step.sessionId !== sessionId), ...steps].slice(-20),
          }))
        }
        useAppStore.getState().setGitResult({
          sessionId,
          ok: !!event?.ok,
          branch: event?.branch || '',
          pr_url: event?.pr_url || '',
          commit: event?.commit || '',
          fix_url: event?.fix_url || '',
          next: event?.next || '',
          verified: event?.verified || [],
        })
        refreshRepoBranch(sessionId)
      },
      (ev) => { useAppStore.getState().applyToolActivity(sessionId, ev) },
      (event) => {
        useAppStore.getState().pushLocalTerminalLine({
          sessionId,
          command: event?.command || 'local',
          stdout: event?.stdout || '',
          stderr: event?.stderr || '',
          exit_code: event?.exit_code ?? 1,
          level: event?.level,
          title: event?.title,
          target: event?.target,
        })
      },
      (command, reply, meta) => {
        useAppStore.getState().setLocalApproval({
          sessionId,
          command,
          reply,
          level: meta?.level,
          title: meta?.title,
          target: meta?.target,
          summary: meta?.summary,
          cwd: meta?.cwd,
        })
      },
      (phase) => { setStreamPhase(phaseRank(phase)) },
      (note) => {
        const id = String(note?.change_id || '')
        if (!id) return
        useAppStore.getState().setQaNote(sessionId, id, note.qa_result || {
          verdict: note.level, summary: note.message, machine_verified: !!note.machine_verified,
        })
      },
    )
    abortMapRef.current.set(sessionId, ctrl)
  }, [sessionFiles, clearStaleFileRequest]) // all setters + clearStaleFileRequest are stable; only sessionFiles can change

  const prevStreamingRef = useRef<Record<string, boolean>>({})
  const beginStreamRef = useRef<(sid: string, text: string) => void>(() => {})
  useEffect(() => {
    const prev = prevStreamingRef.current
    const now: Record<string, boolean> = {}
    const ids = new Set([...Object.keys(prev), ...Object.keys(streamingSessions)])
    for (const sid of ids) {
      const live = !!streamingSessions[sid]?.isStreaming
      now[sid] = live
      if (!prev[sid] || live) continue
      const immediate = pendingImmediateRef.current
      if (immediate && immediate.sid === sid) {
        pendingImmediateRef.current = null
        beginStreamRef.current(sid, immediate.text)
        continue
      }
      const outcome = streamOutcomeRef.current[sid] || 'clean'
      delete streamOutcomeRef.current[sid]
      const store = useAppStore.getState()
      if (outcome !== 'clean') {
        store.setSteerPaused(sid, true)
        continue
      }
      if (store.steerPaused[sid]) continue
      const next = store.takeFirstQueued(sid)
      if (!next) continue
      beginStreamRef.current(sid, serializePastedBlocks(next.text, next.pasted))
    }
    prevStreamingRef.current = now
  }, [streamingSessions])

  // ── Human-in-the-loop file request handlers ────────────────────────────
  const handleFileRequestUpload = () => fileRequestInputRef.current?.click()

  const handleFileRequestFileChosen = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''            // allow re-selecting the same filename later
    const req = fileRequest
    if (!file || !req) return
    const sizeErr = validateFileSize(file.name, file.size)
    if (sizeErr) { setError(sizeErr); return }
    setFileRequestBusy(true)
    try {
      const content = await file.text()
      const sent = req.respond({ filename: file.name, content })
      if (!sent) {
        // Back-channel is dead — clicking again would never help, so clear
        // the banner immediately instead of leaving a "Sending…" spinner.
        setFileRequestBusy(false)
        setFileRequest(null)
        setError('Connection to the agent was lost — please resend your message.')
      }
    } catch {
      setFileRequestBusy(false)
      setError('Could not read that file — please try again or skip.')
    }
  }

  const handleFileRequestSkip = () => {
    if (!fileRequest) return
    setFileRequestBusy(true)
    const sent = fileRequest.respond({ action: 'skip' })
    if (!sent) {
      setFileRequestBusy(false)
      setFileRequest(null)
      setError('Connection to the agent was lost — please resend your message.')
    }
  }

  const handleModelChange = async (modelId: string) => {
    if (!settings) return
    setModelPickerOpen(false)
    try {
      await api.settings.update({ ...settings, architect_model: modelId })
      const updated = await api.settings.get()
      setSettings(updated)
    } catch { toast.error('Failed to update model') }
  }

  const newChat = async () => {
    // Concurrent sessions: don't abort background streams
    try {
      const inherited = sessions.find(s => s.id === activeSessions)?.repository_id
      const s = await api.chat.createSession({ title: 'New Chat', repository_id: inherited || undefined })
      const updated = await api.chat.getSessions()
      setSessions(updated)
      setActiveSession(s.id)
      setMessages([])
      setSessionFiles([])
    } catch {
      toast.error('Failed to create chat')
    }
  }

  const ensureSession = async () => {
    if (activeSessions) return activeSessions
    const inherited = sessions.find(s => s.id === activeSessions)?.repository_id
    const s = await api.chat.createSession({ title: input.slice(0, 40) || 'New Chat', repository_id: inherited || undefined })
    const updated = await api.chat.getSessions()
    setSessions(updated)
    setActiveSession(s.id)
    return s.id
  }

  // ── File upload ───────────────────────────────────────
  const uploadFiles = useCallback(async (fileList: FileList | File[]) => {
    // Convert FileList → Array SYNCHRONOUSLY before any awaits.
    // FileList objects tied to a cleared <input> can lose their entries
    // once e.target.value = '' runs while an async ensureSession() is in-flight.
    let files = Array.from(fileList)
    if (!files.length) return

    // ── Zip extraction ───────────────────────────────────
    const zipFiles = files.filter(f => f.name.toLowerCase().endsWith('.zip'))
    const nonZipFiles = files.filter(f => !f.name.toLowerCase().endsWith('.zip'))

    if (zipFiles.length > 0) {
      const JSZip = (await import('jszip')).default
      const SKIP_DIRS = ['node_modules', '.git', '__pycache__', '.next', 'dist', 'build', '.venv', 'venv']
      const SKIP_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'svg', 'ico', 'woff', 'woff2', 'ttf', 'eot', 'otf', 'mp4', 'mp3', 'zip', 'tar', 'gz', 'exe', 'dll', 'so', 'dylib', 'lock']
      const SKIP_FILES = ['.ds_store', 'thumbs.db', '.gitignore', 'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml']

      const extracted: File[] = []
      for (const zipFile of zipFiles) {
        try {
          const zip = await JSZip.loadAsync(zipFile)
          const entries = Object.entries(zip.files)
          let skipped = 0
          for (const [path, entry] of entries) {
            if (entry.dir) continue
            const parts = path.split('/')
            const filename = parts[parts.length - 1]
            const ext = filename.split('.').pop()?.toLowerCase() || ''
            // Skip junk dirs, binary exts, hidden files, lock files
            if (parts.some(p => SKIP_DIRS.includes(p))) { skipped++; continue }
            if (SKIP_EXTS.includes(ext)) { skipped++; continue }
            if (SKIP_FILES.includes(filename.toLowerCase())) { skipped++; continue }
            if (filename.startsWith('.')) { skipped++; continue }
            const content = await entry.async('string')
            // Use full path as filename to preserve context (e.g. src/components/App.tsx)
            extracted.push(new File([content], path, { type: 'text/plain' }))
          }
          const msg = skipped > 0
            ? `Extracted ${extracted.length} files from ${zipFile.name} (${skipped} skipped)`
            : `Extracted ${extracted.length} files from ${zipFile.name}`
          toast.success(msg)
        } catch (e: any) {
          toast.error(`Failed to extract ${zipFile.name}: ${e.message}`)
        }
      }
      files = [...nonZipFiles, ...extracted]
      if (!files.length) return
    }

    const sessionId = await ensureSession()
    setUploadingFiles(true)
    const uploadOne = async (file: File) => {
      // ── File size validation ─────────────────────────────────────────
      const sizeErr = validateFileSize(file.name, file.size)
      if (sizeErr) { toast.error(sizeErr); return null }

      const language = getLanguage(file.name)
      const ext = file.name.split('.').pop()?.toLowerCase() || ''
      const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'svg', 'heic', 'heif']
      const BINARY_EXTS = ['pdf', 'xlsx', 'xls']
      let isImage = !!(file.type && file.type.startsWith('image/')) || IMAGE_EXTS.includes(ext)
      const isBinary = BINARY_EXTS.includes(ext)
      let detectedMime = file.type || ''

      // ── DIAGNOSTIC TOAST — visible on device screen ─────────────────────────
      // Shows raw file properties so we can see exactly what iOS Chrome sends.
      // Remove after the iOS upload bug is fixed.
      console.log(`[upload] ${file.name} type="${file.type}" ext="${ext}" img=${isImage}`)

      // ── Magic byte fallback ────────────────────────────────────────────────
      if (!isImage && !isBinary) {
        try {
          const hdr = new Uint8Array(await file.slice(0, 12).arrayBuffer())
          if (hdr[0] === 0xFF && hdr[1] === 0xD8 && hdr[2] === 0xFF) {
            isImage = true; detectedMime = 'image/jpeg'
          } else if (hdr[0] === 0x89 && hdr[1] === 0x50 && hdr[2] === 0x4E && hdr[3] === 0x47) {
            isImage = true; detectedMime = 'image/png'
          } else if (hdr[0] === 0x47 && hdr[1] === 0x49 && hdr[2] === 0x46 && hdr[3] === 0x38) {
            isImage = true; detectedMime = 'image/gif'
          } else if (hdr[0] === 0x52 && hdr[1] === 0x49 && hdr[2] === 0x46 && hdr[3] === 0x46 &&
                     hdr[8] === 0x57 && hdr[9] === 0x45 && hdr[10] === 0x42 && hdr[11] === 0x50) {
            isImage = true; detectedMime = 'image/webp'
          } else if (hdr[4] === 0x66 && hdr[5] === 0x74 && hdr[6] === 0x79 && hdr[7] === 0x70) {
            isImage = true; detectedMime = 'image/heic'
          }
          if (isImage) {
            toast.info(`🔬 Magic bytes → ${detectedMime}`)
            console.log(`[IMG-UPLOAD] Magic bytes → ${detectedMime} for "${file.name}"`)
          }
        } catch (e: any) {
          console.warn(`[IMG-UPLOAD] Magic byte check failed: ${e.message}`)
        }
      }

      let uploadBody: { filename: string; content: string; language?: string; base64_data?: string; file_type?: string }

      if (isImage) {
        // ── Multipart upload ──────────────────────────────────────────────────
        console.log(`[upload] multipart path for "${file.name}"`)
        console.log(`[IMG-UPLOAD] Multipart: ${file.name} ${(file.size / 1024 / 1024).toFixed(1)}MB type=${file.type}`)
        const formData = new FormData()
        formData.append('file', file)
        formData.append('filename', file.name)
        try {
          const result = await retryRateLimited(
            () => api.sessionFiles.uploadMultipart(sessionId, formData),
            { onRetry: (attempt, delay, err) => {
                console.warn(`[upload] ${file.name} rate-limited — retry ${attempt} in ${delay}ms`)
                clientLog('upload_retry', {
                  filename: file.name, route: 'multipart', attempt, delay_ms: delay,
                  status: (err as { status?: number })?.status,
                }, sessionId)
              } },
          )
          addSessionFile(result)
          return result
        } catch (e: any) {
          console.error('[upload] multipart error:', file.name, e?.status, e)
          throw e
        }
      } else if (isBinary) {
        // PDF or Excel — read as base64, let backend extract text
        const base64Data = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(reader.result as string)
          reader.onerror = reject
          reader.readAsDataURL(file)
        })
        const fileType = ext === 'pdf' ? 'pdf' : 'excel'
        uploadBody = { filename: file.name, content: '', base64_data: base64Data, language, file_type: fileType }
      } else {
        // ── DIAGNOSTIC: should never reach here for images ────────────────────
        console.log(`[upload] text path for "${file.name}" (ext="${ext}" type="${file.type}")`)
        // Text / code — existing behavior. Report that this file went down the
        // TEXT path (the branch the old red "⚠️ TEXT path" toast flagged): an
        // image mis-routed here is exactly the kind of browser-side failure
        // that was previously unprovable.
        clientLog('upload_text_path', {
          filename: file.name, ext, type: file.type || '',
        }, sessionId)
        const content = await file.text()
        uploadBody = { filename: file.name, content, language }
      }

      try {
        const payloadSize = JSON.stringify(uploadBody).length
        console.log(`[upload] Sending ${file.name} (${(payloadSize / 1024).toFixed(0)}KB)`)
        const result = await retryRateLimited(
          () => api.sessionFiles.upload(sessionId, uploadBody),
          { onRetry: (attempt, delay, err) => {
              console.warn(`[upload] ${file.name} rate-limited — retry ${attempt} in ${delay}ms`)
              clientLog('upload_retry', {
                filename: file.name, route: 'json', attempt, delay_ms: delay,
                status: (err as { status?: number })?.status,
              }, sessionId)
            } },
        )
        addSessionFile(result)
        return result
      } catch (e: any) {
        console.error('[upload] fetch error:', file.name, e?.status, e)
        throw e
      }
    }

    // ── Bounded concurrency + truthful reporting ────────────────────────────
    // `Promise.all` over every file at once overran the 120-req/60s limiter and
    // silently lost 17 of 165 files to 429s in session c72c446e, while the UI
    // still claimed "165 files ready" (it counted SELECTED files, not ACCEPTED
    // ones). Now: at most UPLOAD_CONCURRENCY in flight, 429s are retried with
    // the server's own Retry-After, and the toast reports what actually landed.
    const outcomes = await runWithConcurrency(
      files.map(file => () => uploadOne(file)),
      UPLOAD_CONCURRENCY,
    )
    setUploadingFiles(false)

    // Report each file that did NOT land, so a retry storm / silent loss is
    // reconstructable from the exportable log (filename + status + message
    // only — never file contents).
    outcomes.forEach((o, i) => {
      if (!o.ok) {
        const err = (o as { ok: false; error: any }).error
        clientLog('upload_failed', {
          filename: files[i]?.name ?? 'unknown',
          status: err?.status,
          message: String(err?.message ?? err ?? 'upload failed').slice(0, 300),
        }, activeSessions ?? undefined)
      }
    })

    const accepted = outcomes.filter(o => o.ok && o.value).length
    const rejected = files.length - accepted
    if (rejected === 0) {
      toast.success(`${accepted} file${accepted !== 1 ? 's' : ''} ready`)
    } else {
      const firstErr = outcomes.find(o => !o.ok) as { ok: false; error: any } | undefined
      const reason = firstErr?.error?.message || 'upload failed'
      toast.error(
        `${accepted} of ${files.length} file${files.length !== 1 ? 's' : ''} attached — ` +
        `${rejected} failed (${reason}). The failed files are NOT in this session; ` +
        `re-attach them before asking for edits.`,
      )
    }
    textareaRef.current?.focus()
  }, [activeSessions])

  const handleFileInput = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files?.length) {
      uploadFiles(e.target.files)
      e.target.value = ''
    }
  }

  // Drag and drop
  const handleDragOver = (e: React.DragEvent) => { e.preventDefault(); setIsDragging(true) }
  const handleDragLeave = (e: React.DragEvent) => { e.preventDefault(); setIsDragging(false) }
  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    setIsDragging(false)
    const files = Array.from(e.dataTransfer.files).filter(f => {
      const ext = f.name.split('.').pop()?.toLowerCase() || ''
      return ['py','js','ts','tsx','jsx','go','rs','java','cs','rb','php','swift','kt','html','css','json','yaml','yml','toml','md','sh','sql','cpp','c','h','png','jpg','jpeg','webp','gif','bmp','pdf','csv','xlsx','xls','txt'].includes(ext)
    })
    if (files.length) uploadFiles(files)
  }

  const removeFile = async (fileId: string) => {
    if (!activeSessions) return
    try {
      await api.sessionFiles.delete(activeSessions, fileId)
      removeSessionFile(fileId)
    } catch {}
  }

  // ── Send message ──────────────────────────────────────
  // Retry-with-QA (trace 414dfaef): `overrideText`, when provided, is sent
  // through the EXACT same real pathway as a normal typed message (steer
  // injection while streaming, or a fresh send) instead of a parallel
  // one-off implementation — this is deliberately the same mechanism the
  // user was already using by hand (copy/paste a QA report into the box),
  // just automated behind a button. `input` is only read/cleared when no
  // override is given, so it never clobbers whatever the user was mid-typing.
  const launchFresh = useCallback((sid: string, text: string, isFirst = false) => {
    const autoNameSession = () => {
      api.chat.renameSession(sid, messageTitle(text))
        .then(() => api.chat.getSessions().then(setSessions).catch(() => {}))
        .catch(() => {})
    }
    addMessage({
      id: Date.now().toString(),
      session_id: sid,
      role: 'user',
      content: text,
      created_at: new Date().toISOString(),
    })
    sentMessageRef.current = text
    sentMessageMapRef.current.set(sid, text)
    setSessionStreaming(sid, true)
    useAppStore.getState().beginToolActivity(sid)
    setSessionStreamProgress(sid, 'Thinking...')
    cancelStreamFrames()
    setSessionStreamingMessage(sid, '')
    setProgressHistory(['Thinking...'])
    setThinkingText('')
    setStreamPhase(0)
    setIsThinking(false)
    setIsBuildingEdit(false)
    thinkingTextRef.current = ''
    webSearchSourcesRef.current = []
    setWebSearchLive(null)
    progressHistoryRef.current = ['Thinking...']
    doStream(sid, text, isFirst, autoNameSession)
  }, [doStream, addMessage, setSessions, setSessionStreaming, setSessionStreamProgress, setSessionStreamingMessage])
  beginStreamRef.current = (sid, text) => { launchFresh(sid, text, false) }

  const clearDraft = () => {
    setInput('')
    setPasteUndo(null)
    useAppStore.getState().clearPastedBlocks(draftKey)
    if (pickedElements.length > 0) clearPickedElements()
    if (browserShots.length > 0) clearBrowserShots()
    if (textareaRef.current) textareaRef.current.style.height = 'auto'
  }

  // `mode` while a run is active: queue waits, now steers at the next tool
  // boundary. A plain send (plan answers, QA retry) uses 'auto'.
  const handleSend = useCallback(async (overrideText?: string, mode: 'auto' | 'queue' | 'now' = 'auto') => {
    const typed = (overrideText !== undefined ? overrideText : input).trim()
    const blocks = overrideText !== undefined ? [] : pastedBlocks
    if (!typed && blocks.length === 0) return
    const storedText = overrideText !== undefined ? typed : appendPickedElementsContext(typed, pickedElements, browserShots)
    const payload = serializePastedBlocks(storedText, blocks)
    clientLog('chat_handle_send_invoked', { isOverride: overrideText !== undefined, isStreaming, mode, length: payload.length }, activeSessions || '')

    if (isStreaming) {
      qaRetryRef.current = false
      const sid = activeSessions
      if (!sid) return
      const waitingOnFile = !!(fileRequest && fileRequest.sessionId === sid)
      const ctrl = abortMapRef.current.get(sid) as SteerStream | undefined
      const canSteer = !waitingOnFile && payload.length <= 4000 && !!ctrl?.isSteerLive?.()
      if (mode === 'now' && canSteer) {
        const id = `steer${Date.now().toString(36)}`
        addMessage({
          id,
          session_id: sid,
          role: 'user',
          content: payload,
          created_at: new Date().toISOString(),
          _steerStatus: 'sending',
        })
        if (ctrl?.sendSteer(id, payload)) {
          if (overrideText === undefined) clearDraft()
          return
        }
        useAppStore.getState().removeMessage(id)
      }
      if (mode === 'now' && !waitingOnFile && !canSteer) {
        pendingImmediateRef.current = { sid, text: payload }
        streamOutcomeRef.current[sid] = 'stopped'
        useAppStore.getState().setSteerPaused(sid, true)
        abortMapRef.current.get(sid)?.abort()
        abortMapRef.current.delete(sid)
        saveAbortedMessage(sid)
        if (overrideText === undefined) clearDraft()
        return
      }
      useAppStore.getState().enqueueSteer(sid, {
        id: `q${Date.now().toString(36)}`,
        text: storedText,
        pasted: blocks,
        status: 'queued',
      })
      if (overrideText === undefined) clearDraft()
      return
    }

    if (!settings?.openai_api_key_set && !(settings as any)?.anthropic_api_key_set) {
      setError('Add your API key (OpenAI or Anthropic) in Settings first.')
      return
    }
    setError(null)
    if (overrideText === undefined) clearDraft()
    stickToBottomRef.current = true
    jumpToBottom(scrollContainerRef.current)
    const sessionId = await ensureSession()
    launchFresh(sessionId, payload, messages.length === 0)
  }, [input, isStreaming, settings, activeSessions, pastedBlocks, pickedElements, browserShots, doStream, fileRequest, draftKey, messages.length, launchFresh, jumpToBottom])

  // handleSend's identity changes with the draft and stream state. Message is
  // memoized on onRetryWithQA, so a fresh callback would re-render every row
  // on each keystroke. Keep one stable function for the cards.
  const handleSendRef = useRef(handleSend)
  handleSendRef.current = handleSend
  const stableSend = useCallback((overrideText?: string, mode: 'auto' | 'queue' | 'now' = 'auto') => {
    if (typeof overrideText === 'string' && /^\s*QA failed for\b/i.test(overrideText)) {
      qaRetryRef.current = true
    }
    return handleSendRef.current(overrideText, mode)
  }, [])

  const gitFollowup = useAppStore(s => s.gitFollowup)
  useEffect(() => {
    if (!gitFollowup) return
    useAppStore.getState().setGitFollowup(null)
    void handleSend(gitFollowup)
  }, [gitFollowup, handleSend])

  const handleKey = (e: React.KeyboardEvent) => {
    if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey)) return
    e.preventDefault()
    if (isStreaming && e.shiftKey) void handleSend(undefined, 'now')
    else if (isStreaming) void handleSend(undefined, 'queue')
    else void handleSend()
  }

  const onComposerPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (e.clipboardData.files?.length) return
    const text = e.clipboardData.getData('text')
    if (!text || !shouldPillPaste(text)) return
    e.preventDefault()
    useAppStore.getState().addPastedBlock(draftKey, { id: newPastedId(), text })
  }

  const collapseToPill = () => {
    const ta = textareaRef.current
    const start = ta?.selectionStart ?? 0
    const end = ta?.selectionEnd ?? 0
    const selected = ta ? start !== end : false
    const chunk = selected ? input.slice(start, end) : input
    if (!chunk.trim()) return
    if (!selected && !shouldPillPaste(chunk)) return
    useAppStore.getState().addPastedBlock(draftKey, { id: newPastedId(), text: chunk })
    setInput(selected ? input.slice(0, start) + input.slice(end) : '')
    if (ta) ta.style.height = 'auto'
  }

  const convertPastedToText = (block: PastedBlock) => {
    const ta = textareaRef.current
    const start = ta?.selectionStart ?? input.length
    const end = ta?.selectionEnd ?? input.length
    const next = input.slice(0, start) + block.text + input.slice(end)
    setInput(next)
    useAppStore.getState().removePastedBlock(draftKey, block.id)
    setPasteUndo(block)
    requestAnimationFrame(() => {
      if (!textareaRef.current) return
      const caret = start + block.text.length
      textareaRef.current.focus()
      textareaRef.current.setSelectionRange(caret, caret)
    })
  }

  const hasFiles = sessionFiles.length > 0
  const hiddenComposerFileIds = new Set<string>([
    ...browserShots.map((shot) => shot.fileId),
    ...pickedElements.flatMap((el) => el.screenshotFileId ? [el.screenshotFileId] : []),
  ])
  const trayFiles = sessionFiles.filter((file) => !hiddenComposerFileIds.has(file.id))

  // Clarifying-question card: live SSE event first, else derived from the last
  // saved message (reload). Plan mode only — answers go out as a Plan turn, so
  // showing the card in another mode would send them to the wrong pipeline.
  const lastMessage: any = messages[messages.length - 1]
  const planQuestionsToShow = (
    effectiveMode === 'plan' && !isStreaming
      ? (pendingPlanQuestions
          ?? (lastMessage?.role === 'assistant' ? normalizeQuestions(lastMessage._plan_questions) : null))
      : null
  )

  return (
    <div
      className="flex flex-1 flex-col min-h-0 h-full w-full relative"
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {/* Drag overlay */}
      {isDragging && (
        <div className="absolute inset-0 z-50 bg-accent/10 border-2 border-dashed border-accent rounded-xl flex items-center justify-center pointer-events-none">
          <div className="text-center">
            <AttachFile sx={{ fontSize: 32 }} className="text-accent mx-auto mb-2" />
            <p className="text-accent font-semibold text-sm">Drop files here</p>
            <p className="text-accent/60 text-xs mt-1">py, ts, js, go, rs, and more</p>
          </div>
        </div>
      )}

      {/* Hidden file input */}
      <input
        ref={fileInputRef}
        type="file"
        multiple
        accept=".py,.js,.ts,.tsx,.jsx,.go,.rs,.java,.cs,.rb,.php,.swift,.kt,.html,.css,.scss,.sass,.less,.json,.jsonl,.ndjson,.xml,.yaml,.yml,.toml,.ini,.cfg,.env,.properties,.md,.rst,.txt,.sh,.bash,.zsh,.fish,.sql,.cpp,.c,.h,.hpp,.cc,.cxx,.m,.mm,.vue,.svelte,.astro,.prisma,.graphql,.gql,.proto,.r,.R,.scala,.dart,.lua,.zig,.v,.nim,.ex,.exs,.erl,.hs,.ml,.clj,.tf,.hcl,.dockerfile,.conf,.nginx,.log,.diff,.patch,.tex,.bib,.makefile,image/*,.pdf,.csv,.tsv,.xlsx,.xls,.zip,.tar,.gz,.7z,.rar"
        className="hidden"
        onChange={handleFileInput}
      />

      {/* Header */}
      <div className="flex items-center justify-between px-4 py-2.5 border-b border-border bg-base/50 flex-shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <Bolt sx={{ fontSize: 13 }} className="text-accent flex-shrink-0" />
          <span className="text-sm font-semibold text-ink">
            SurgicalAI
          </span>
          {((hasPlan && !planTabHidden) || !hosted) && (
            <div className="flex items-center gap-0.5 ml-1">
              <button
                type="button"
                onClick={() => { setBrowserOpen(false); setChatView('chat') }}
                className={`text-[12px] font-semibold px-2 py-0.5 rounded-md ${view === 'chat' ? 'bg-overlay text-ink' : 'text-muted hover:text-ink'}`}
              >
                Chat
              </button>
              {hasPlan && !planTabHidden && (
                <>
                  <button
                    type="button"
                    onClick={() => { setBrowserOpen(false); setChatView('plan') }}
                    className={`text-[12px] font-semibold px-2 py-0.5 rounded-md inline-flex items-center gap-1 ${view === 'plan' ? 'bg-overlay text-ink' : 'text-muted hover:text-ink'}`}
                  >
                    Plan
                    {planStatusBadge(planPhase, planTasks) && (
                      <span className="text-[10px] font-medium text-accent">{planStatusBadge(planPhase, planTasks)}</span>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={closePlanTab}
                    title="Close plan"
                    className="text-[12px] text-muted hover:text-ink px-1"
                  >
                    ×
                  </button>
                </>
              )}
              {!hosted && (
                <button
                  type="button"
                  onClick={() => setBrowserOpen(true)}
                  className={`text-[12px] font-semibold px-2 py-0.5 rounded-md ${view === 'browser' ? 'bg-overlay text-ink' : 'text-muted hover:text-ink'}`}
                >
                  Browser
                </button>
              )}
              {view === 'browser' && (
                <button
                  type="button"
                  onClick={() => setBrowserOpen(false)}
                  title="Close browser"
                  className="text-[12px] text-muted hover:text-ink px-1"
                >
                  ×
                </button>
              )}
            </div>
          )}
          {hasPlan && planTabHidden && (
            <button
              type="button"
              onClick={() => { setBrowserOpen(false); openPlanTab() }}
              className="text-[12px] font-semibold px-2 py-0.5 rounded-md text-muted hover:text-ink border border-border"
            >
              Plan
            </button>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {activeSessions && (
            <button
              onClick={() => { navigator.clipboard.writeText(activeSessions); }}
              className="text-[10px] font-mono text-muted/50 hover:text-accent bg-overlay/40 hover:bg-overlay px-1.5 py-0.5 rounded transition-colors leading-none"
              title={`Session ID: ${activeSessions}\nClick to copy`}
            >
              {activeSessions.slice(0, 8)}
            </button>
          )}
          {/* Inline model picker */}
          <div className="relative">
            <button
              onClick={() => setModelPickerOpen(v => !v)}
              className="text-[11px] font-mono text-muted/70 hover:text-accent bg-overlay/40 hover:bg-overlay px-1.5 py-0.5 rounded transition-colors leading-none flex items-center gap-1 max-w-[180px]"
              title={
                agentRequiresClaudeForCurrentModel
                  ? `${settings?.architect_model || 'claude-sonnet-4-6'} — Agent Mode requires a Claude model. This will silently run as a normal single-pass edit instead of multi-agent tasks.`
                  : 'Change model'
              }
            >
              {agentRequiresClaudeForCurrentModel && (
                <Warning sx={{ fontSize: 11 }} className="text-warning" />
              )}
              <span className="truncate">
                {settings?.ollama_enabled
                  ? (availableModels.find(m => m.id === (
                      settings.architect_model?.startsWith('ollama:')
                        ? settings.architect_model
                        : `ollama:${settings.ollama_model || 'qwen2.5-coder:7b'}`
                    ))?.name || (settings.ollama_model || 'qwen2.5-coder:7b'))
                  : (settings?.architect_model || 'claude-sonnet-4-6')}
              </span>
              <span className="text-[9px]">▾</span>
            </button>
            {modelPickerOpen && (
              <>
                <div className="fixed inset-0 z-40" onClick={() => setModelPickerOpen(false)} />
                <div className="absolute right-0 top-full mt-1 z-50 bg-surface border border-border rounded-lg shadow-xl py-1 min-w-[220px] max-h-[300px] overflow-y-auto">
                  {effectiveMode === 'agent' && (
                    <div className="px-3 py-1.5 mb-1 border-b border-border/60 text-[10px] text-muted/80 leading-snug">
                      Agent Mode (multi-agent task breakdown) works with Claude models only.
                    </div>
                  )}
                  {availableModels.filter(m => m.role === 'architect').map(m => {
                    const isGpt = m.provider === 'openai'
                    const locked = isGpt && effectiveMode === 'agent'
                    const lockLabel = 'Needs Claude'
                    const lockTitle = `Agent Mode requires a Claude model. Selecting ${m.id} would silently run as a normal single-pass edit instead of multi-agent tasks.`
                    const offlineSelected = settings?.ollama_enabled
                      ? m.id === (settings.architect_model?.startsWith('ollama:')
                        ? settings.architect_model
                        : `ollama:${settings.ollama_model || 'qwen2.5-coder:7b'}`)
                      : settings?.architect_model === m.id
                    return (
                      <button
                        key={m.id}
                        onClick={() => {
                          if (locked) return
                          handleModelChange(m.id)
                          if (settings?.ollama_enabled && m.installed === false) {
                            setSettingsInitialTab('models')
                            setSettingsOpen(true)
                          }
                        }}
                        disabled={locked}
                        title={locked ? lockTitle : undefined}
                        className={`w-full text-left px-3 py-1.5 text-[12px] transition-colors ${
                          locked
                            ? 'opacity-45 cursor-not-allowed select-none'
                            : 'hover:bg-overlay'
                        } ${offlineSelected ? 'text-accent font-medium' : 'text-ink'}`}
                      >
                        <div className="font-mono flex items-center gap-1">
                          {m.provider === 'ollama' ? m.name : m.id}
                          {m.provider === 'ollama' && m.installed === false && (
                            <span className="ml-auto text-[9px] uppercase tracking-wide text-muted shrink-0">Not downloaded</span>
                          )}
                          <ModelCostIndicator cost={m.cost} />
                          {locked && (
                            <span className="ml-auto flex items-center gap-0.5 text-[9px] uppercase tracking-wide text-muted shrink-0">
                              <Lock sx={{ fontSize: 11 }} className="text-muted" />
                              {lockLabel}
                            </span>
                          )}
                        </div>
                        {m.description && <div className="text-[10px] text-muted/70 mt-0.5 truncate">{m.description}</div>}
                      </button>
                    )
                  })}
                </div>
              </>
            )}
          </div>
          <button onClick={() => fileInputRef.current?.click()} className="p-1.5 rounded-lg hover:bg-overlay text-muted hover:text-ink transition-colors" title="Upload files">
            <AttachFile sx={{ fontSize: 13 }} />
          </button>
          <button onClick={newChat} className="p-1.5 rounded-lg hover:bg-overlay text-muted hover:text-ink transition-colors" title="New chat (⌘N)">
            <Add sx={{ fontSize: 14 }} />
          </button>
        </div>
      </div>

      {/* Compacting banner */}
      {isCompacting && (
        <div className="flex items-center justify-center gap-2 px-4 py-2 bg-accent/10 border-b border-accent/20 flex-shrink-0">
          <span className="w-1.5 h-1.5 rounded-full bg-accent animate-pulse" />
          <span className="text-[12px] text-accent font-medium">Compacting conversation history…</span>
        </div>
      )}

      {!hosted && <BrowserApplyReload />}

      {view === 'browser' ? (
        <BrowserTab />
      ) : hasPlan && chatView === 'plan' && !planTabHidden ? (
        <PlanPane placement="tab" />
      ) : (
      <div ref={scrollContainerRef} className="flex-1 min-h-0 overflow-y-auto" style={{ overflowAnchor: 'none' }}>
        <BuildRunHeader sessionId={activeSessions} />
        {messages.length === 0 && !isStreaming ? (
          <div className="min-h-full flex flex-col">
            <EmptyState onUpload={() => fileInputRef.current?.click()} />
          </div>
        ) : (
          <div ref={contentRef} className="min-h-full flex flex-col justify-end py-2">
            {messages.map((msg, i) => (
              <Message key={msg.id || i} msg={msg} sessionId={msg.session_id || activeSessions || ''} onRetryWithQA={stableSend} supersededKey={supersededKeysByMessage(messages)[msg.id] || ''} />
            ))}
            {resumableRun && resumableRun.sid === activeSessions && !isStreaming && (
              <div className="mx-3 mb-2 flex items-center justify-between gap-3 rounded-xl border border-warning/30 bg-warning/10 px-3.5 py-2.5 animate-slide-up">
                <span className="text-[12px] text-ink leading-snug">
                  This task run was interrupted — {resumableRun.tasks.length} task{resumableRun.tasks.length === 1 ? '' : 's'} remaining.
                </span>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    onClick={resumeInterruptedRun}
                    className="text-[11px] font-semibold px-2.5 py-1 rounded-lg text-accent bg-accent/10 border border-accent/20 hover:bg-accent/20 transition-colors"
                  >
                    Resume
                  </button>
                  <button
                    onClick={() => setResumableRun(null)}
                    className="text-[11px] font-medium px-2 py-1 rounded-lg text-muted hover:bg-overlay/60 transition-colors"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            )}
            {creditPause && creditPause.sid === activeSessions && !isStreaming && (
              <div className="mx-3 mb-2 rounded-xl border border-danger/30 bg-danger/10 px-3.5 py-2.5 animate-slide-up">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-[12px] font-semibold text-ink">
                      Anthropic credits exhausted — progress saved
                    </div>
                    <p className="mt-1 text-[11px] text-muted leading-snug">
                      {creditPause.remainingCount} plan step{creditPause.remainingCount === 1 ? '' : 's'} waiting
                      {creditPause.completedEditCount > 0 ? ` · ${creditPause.completedEditCount} edit(s) already done` : ''}
                      {creditPause.heldWriteCount > 0 ? ` · ${creditPause.heldWriteCount} Grok write(s) saved` : ''}
                      . Add credits at console.anthropic.com, then Resume.
                      {creditPause.probing ? ' Checking balance…' : creditPause.creditsOk ? ' Credits detected — ready to resume.' : ' Waiting for credits…'}
                    </p>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      onClick={resumeCreditPause}
                      disabled={!creditPause.creditsOk || isStreaming}
                      className="text-[11px] font-semibold px-2.5 py-1 rounded-lg text-accent bg-accent/10 border border-accent/20 hover:bg-accent/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                      title={creditPause.creditsOk ? 'Resume saved plan' : 'Waiting until Anthropic credits are available'}
                    >
                      Resume
                    </button>
                    <button
                      onClick={dismissCreditPause}
                      className="text-[11px] font-medium px-2 py-1 rounded-lg text-muted hover:bg-overlay/60 transition-colors"
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              </div>
            )}
            <AgentMissionControl />
            {planQuestionsToShow && (
              <PlanQuestionsCard
                key={planQuestionsToShow.map(q => q.id + q.question).join('|')}
                questions={planQuestionsToShow}
                onSubmit={(text) => { void handleSend(text) }}
                canAutoFocus={() => {
                  const ta = textareaRef.current
                  return !ta || (!ta.value && document.activeElement !== ta)
                }}
              />
            )}
            <PlanTracker hintOnly emptyHint={effectiveMode === 'plan' && !planQuestionsToShow} />
            {activeSessions && provisionalEdits[activeSessions] && (
              <div className="px-4">
                <InlineDiffCard result={provisionalEdits[activeSessions]} sessionId={activeSessions} />
              </div>
            )}
            <BuildLiveStack sessionId={activeSessions} isStreaming={isStreaming} />
            {isStreaming && (
              <StreamingBubble content={streamingMessage} progress={streamProgress} progressHistory={progressHistory} thinkingText={thinkingText} isThinking={isThinking} isBuildingEdit={isBuildingEdit} webSearchLive={webSearchLive} sessionId={activeSessions || undefined} model={settings?.architect_model} phase={streamPhase} mode={effectiveMode} />
            )}
            {/* Human-in-the-loop: agent needs a file that isn't in the session */}
            {fileRequest && fileRequest.sessionId === activeSessions && (
              <div className="mx-4 my-3 rounded-xl border border-accent/40 bg-accent/10 px-4 py-3.5 animate-slide-up">
                <div className="flex items-start gap-2.5">
                  <AttachFile sx={{ fontSize: 16 }} className="flex-shrink-0 mt-0.5 text-accent" />
                  <div className="flex-1 min-w-0">
                    <div className="text-[13px] font-semibold text-ink flex items-center gap-1.5">
                      File needed to continue
                      <code className="px-1.5 py-0.5 rounded bg-surface/70 border border-border text-[11px] font-mono text-accent">{fileRequest.filename}</code>
                    </div>
                    <p className="mt-1 text-[12px] text-muted leading-snug">{fileRequest.message}</p>
                    <div className="mt-2.5 flex items-center gap-2">
                      <button
                        onClick={handleFileRequestUpload}
                        disabled={fileRequestBusy}
                        className="text-[12px] font-semibold px-3 py-1.5 rounded-lg text-white bg-accent hover:bg-accent/90 disabled:opacity-50 disabled:cursor-not-allowed transition-colors inline-flex items-center gap-1.5"
                      >
                        <AttachFile sx={{ fontSize: 13 }} />
                        {fileRequestBusy ? 'Sending…' : 'Upload file'}
                      </button>
                      <button
                        onClick={handleFileRequestSkip}
                        disabled={fileRequestBusy}
                        className="text-[12px] font-medium px-2.5 py-1.5 rounded-lg text-muted hover:bg-overlay/60 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                      >
                        Skip
                      </button>
                      <span className="text-[10.5px] text-muted/60 ml-auto">Waiting… the run resumes as soon as you respond</span>
                    </div>
                  </div>
                </div>
                <input
                  ref={fileRequestInputRef}
                  type="file"
                  className="hidden"
                  onChange={handleFileRequestFileChosen}
                />
              </div>
            )}
            {error && (
              <div className="mx-4 my-3 flex items-start gap-2.5 px-3.5 py-3 bg-danger/10 border border-danger/30 rounded-xl text-sm text-danger">
                <Warning sx={{ fontSize: 15 }} className="flex-shrink-0 mt-0.5" />
                <span>{error}</span>
                <button onClick={() => setError(null)} className="ml-auto p-0.5 hover:text-danger">
                  <Close sx={{ fontSize: 11 }} />
                </button>
              </div>
            )}
          </div>
        )}
      </div>
      )}

      {view !== 'browser' && (
      <>
      {/* Apply All — single click to apply every pending change across all files */}
      {activeSessions && !isStreaming && (
        <div className="px-3 pt-2 flex-shrink-0">
          <ApplyAllButton
            messages={messages}
            sessionId={activeSessions}
            sessionFiles={sessionFiles}
            setSessionFiles={setSessionFiles}
          />
        </div>
      )}

      {/* Input area */}
      <div className="border-t border-border p-3 flex-shrink-0 bg-base/50">
        {/* Session file drawer — single docked source of truth atop the composer */}
        {activeSessions && trayFiles.length > 0 && (
          <SessionFilesTray
            sessionId={activeSessions}
            sessionFiles={trayFiles}
            onAddFiles={() => fileInputRef.current?.click()}
            onRemove={removeFile}
          />
        )}
        {uploadingFiles && (
          <div className="mb-2.5 flex items-center gap-1.5 px-2.5 py-1 bg-surface/60 border border-border rounded-lg w-fit">
            <span className="text-[11px] text-muted/70 animate-pulse">Uploading...</span>
          </div>
        )}

        <QueuedMessagesTray
          items={steerQueue}
          paused={steerPaused}
          layout="desktop"
          onSendNow={(item) => {
            const store = useAppStore.getState()
            store.removeSteer(activeSessions || '', item.id)
            const payload = serializePastedBlocks(item.text, item.pasted)
            if (isStreaming) void handleSend(payload, 'now')
            else if (activeSessions) launchFresh(activeSessions, payload, false)
          }}
          onEdit={(item) => {
            useAppStore.getState().removeSteer(activeSessions || '', item.id)
            const parsed = parsePastedBlocks(item.text)
            setInput((cur) => [cur.trim(), parsed.visibleText || item.text].filter(Boolean).join('\n\n'))
            for (const block of [...parsed.blocks, ...item.pasted]) {
              useAppStore.getState().addPastedBlock(draftKey, block)
            }
          }}
          onDelete={(id) => useAppStore.getState().removeSteer(activeSessions || '', id)}
          onMove={(id, dir) => useAppStore.getState().moveSteer(activeSessions || '', id, dir)}
          onReorder={(fromId, toId) => useAppStore.getState().reorderSteer(activeSessions || '', fromId, toId)}
          onResume={() => {
            if (!activeSessions) return
            useAppStore.getState().setSteerPaused(activeSessions, false)
            if (!isStreaming) {
              const next = useAppStore.getState().takeFirstQueued(activeSessions)
              if (next) launchFresh(activeSessions, serializePastedBlocks(next.text, next.pasted), false)
            }
          }}
          onClear={() => { if (activeSessions) useAppStore.getState().clearSteerQueue(activeSessions) }}
        />
        {shouldPillPaste(input) && <CollapseHint onCollapse={collapseToPill} />}

        {/* Prompt templates — quick-start chips */}
        {!isStreaming && (
          <div className="mb-2.5 flex flex-wrap gap-1.5">
            {[
              { Icon: LightbulbOutlined, label: 'Explain this', prompt: 'Explain what this code does in detail. Cover the logic, patterns used, and any potential issues.' },
              { Icon: BugReport, label: 'Find bugs', prompt: 'Review this code for bugs, edge cases, and potential runtime errors. List each issue found.' },
              { Icon: Security, label: 'Error handling', prompt: 'Add comprehensive error handling. Use specific exception types and handle edge cases.' },
              { Icon: Biotech, label: 'Write tests', prompt: 'Write unit tests for this code. Cover happy path, edge cases, and error cases.' },
              { Icon: AutoFixHigh, label: 'Refactor', prompt: 'Refactor this code for readability and maintainability. Improve naming and reduce complexity.' },
              { Icon: AccountTree, label: 'Project Structure', prompt: 'Analyze the uploaded files and produce a clean markdown outline of the project architecture. Use 3–4 top-level sections (e.g. Frontend, Backend, Services, Data). Under each section list the key modules/files with a one-line description. Keep it under 20 lines total. Use plain markdown — no diagrams, no code blocks.' },
            ].map(({ Icon, label, prompt }) => (
              <button
                key={label}
                onClick={() => { setInput(prompt); textareaRef.current?.focus() }}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-surface/60 border border-border/60 text-[11px] text-muted hover:text-ink hover:border-border transition-colors"
              >
                <Icon sx={{ fontSize: 13 }} />
                {label}
              </button>
            ))}
          </div>
        )}

        {/* Persistent mode chip — always in direct line of sight before typing,
            so the active mode is never buried in a toolbar dropdown. */}
        {planPhase === 'implementing' && (
          <div className="mb-1.5 flex items-center gap-2">
            <button
              type="button"
              onClick={openPlanTab}
              className="text-left text-[12px] text-accent font-medium"
            >
              {(() => {
                const running = planTasks.find(t => t.status === 'running')
                const index = running ? planTasks.indexOf(running) + 1 : planTasks.filter(t => t.status === 'done').length
                const where = running ? ` · ${running.filename || running.title} · ${running.symbol}` : ''
                return `Step ${index} of ${planTasks.length}${where} · View plan`
              })()}
            </button>
            {planRunId && (
              <button
                type="button"
                onClick={() => { api.stream.stopBuild(planRunId).catch(() => {}) }}
                className="text-[12px] font-medium text-danger"
              >
                Stop
              </button>
            )}
          </div>
        )}
        {(planPhase === 'ready' || planPhase === 'blocked') && planTasks.some(t => t.status === 'pending' || t.status === 'blocked') && (
          <button
            type="button"
            onClick={() => { openPlanTab(); requestPlanBuild() }}
            className="mb-1.5 text-left text-[12px] text-accent font-medium"
          >
            Build from plan · {planTasks.filter(t => t.status === 'pending' || t.status === 'blocked').length} step{planTasks.filter(t => t.status === 'pending' || t.status === 'blocked').length === 1 ? '' : 's'} left
          </button>
        )}
        <div className="mb-1.5 flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => { if (effectiveMode === 'plan' && hasPlan) openPlanTab() }}
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold ${MODE_COLOR[effectiveMode].bg} ${MODE_COLOR[effectiveMode].text}`}
          >
            {(() => { const I = MODE_META[effectiveMode].icon; return <I sx={{ fontSize: 11 }} /> })()}
            {MODE_META[effectiveMode].label} Mode
          </button>
        </div>

        {agentRequiresClaudeForCurrentModel && !agentClaudeNoticeDismissed && (
          <div className="mb-1.5 flex items-center gap-2 rounded-lg border border-warning/30 bg-warning/10 px-3 py-1.5 animate-slide-up">
            <Warning sx={{ fontSize: 14 }} className="text-warning shrink-0" />
            <span className="flex-1 text-[11px] text-ink/80 leading-snug">
              Agent Mode needs a Claude model. With <strong>{settings?.architect_model || 'the current model'}</strong> selected, this will silently run as a normal single-pass edit instead of multi-agent tasks.
            </span>
            <button
              onClick={() => setAgentClaudeNoticeDismissed(true)}
              className="text-muted/60 hover:text-ink/80 transition-colors shrink-0"
              title="Dismiss"
            >
              <Close sx={{ fontSize: 14 }} />
            </button>
          </div>
        )}

        {/* Unified input pill — Claude/Tasklet style */}
        <div className={`relative flex flex-col bg-surface/80 border rounded-2xl shadow-lg shadow-black/20 focus-within:shadow-accent/5 transition-all ${
          effectiveMode !== 'edit' ? MODE_COLOR[effectiveMode].border : 'border-border/80 focus-within:border-border'
        }`}>
          <button
            type="button"
            onClick={() => setIsComposerExpanded(prev => !prev)}
            className="absolute top-2 right-2 z-10 h-6 px-2 rounded-md text-[10px] font-medium text-muted/60 hover:text-ink/80 hover:bg-overlay/60 transition-colors flex items-center gap-1"
            title={isComposerExpanded ? 'Collapse input' : 'Expand input'}
          >
            {isComposerExpanded ? '⤡ Collapse' : '⤢ Expand'}
          </button>
          <ComposerPastedTray
            blocks={pastedBlocks}
            warn={pastedTotalChars(pastedBlocks) >= PASTE_WARN_CHARS}
            presentation="popover"
            undo={pasteUndo}
            onUndo={() => {
              if (!pasteUndo) return
              useAppStore.getState().addPastedBlock(draftKey, pasteUndo)
              setInput((cur) => cur.replace(pasteUndo.text, ''))
              setPasteUndo(null)
            }}
            onDismissUndo={() => setPasteUndo(null)}
            onRemove={(id) => useAppStore.getState().removePastedBlock(draftKey, id)}
            onSave={(id, text) => useAppStore.getState().updatePastedBlock(draftKey, id, text)}
            onConvert={convertPastedToText}
          />
          <PickedElementsTray />
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKey}
            onPaste={onComposerPaste}
            disabled={isCompacting}
            placeholder={
              isCompacting
                ? 'Compacting history, please wait…'
                : isStreaming
                  ? 'Add a follow-up. ⌘↵ to queue, ⌘⇧↵ to send now'
                  : hasFiles
                  ? `Ask about your ${sessionFiles.length} file${sessionFiles.length > 1 ? 's' : ''} — "Add X", "Fix Y", "Explain Z"…`
                  : 'Ask anything, or drop files here to edit code…'
            }
            rows={1}
            onInput={(e) => {
              const el = e.currentTarget
              const maxHeight = isComposerExpanded ? 480 : 200
              el.style.height = 'auto'
              el.style.height = Math.min(el.scrollHeight, maxHeight) + 'px'
            }}
            style={{ maxHeight: isComposerExpanded ? 480 : 200 }}
            className="w-full bg-transparent text-sm text-ink placeholder:text-muted/70 resize-none px-4 pr-16 pt-3 pb-2 focus:outline-none leading-relaxed font-[inherit] min-h-[44px] max-h-[200px] overflow-y-auto"
          />
          {/* Bottom toolbar — flex row below textarea, never overlaps */}
          <div className="flex items-center justify-between px-2 pb-2">
            <div className="flex items-center gap-1">
              <button
                onClick={() => fileInputRef.current?.click()}
                className="h-8 w-8 rounded-lg text-muted/70 hover:text-ink/80 hover:bg-overlay/60 transition-colors flex items-center justify-center"
                title="Attach files"
              >
                <AttachFile sx={{ fontSize: 15 }} />
              </button>
              <VoiceButton
                onTranscript={(text) => setInput(prev => prev ? prev + ' ' + text : text)}
                lastResponse={messages.filter(m => m.role === 'assistant' && m.content).slice(-1)[0]?.content}
                disabled={isStreaming || isCompacting}
              />
              {/* "Research" checkbox. See webResearchAvailable comment above. */}
              {webResearchAvailable && (
                <button
                  onClick={toggleWebResearch}
                  disabled={isStreaming || isCompacting}
                  title={webResearchEnabled
                    ? (effectiveMode === 'ask' || effectiveMode === 'plan'
                        ? 'Web research is ON for the next message — the model may search the web before answering.'
                        : 'Web research is ON for the next message — the model may search the web before editing.')
                    : (effectiveMode === 'ask' || effectiveMode === 'plan'
                        ? 'Let the model research the web before answering, if it needs to.'
                        : 'Let the model research the web before making this edit, if it needs to.')}
                  className={`h-8 px-2.5 rounded-lg text-xs font-medium flex items-center gap-1.5 transition-colors disabled:opacity-40 ${
                    webResearchEnabled
                      ? 'bg-sky-500/15 text-sky-400 hover:brightness-110'
                      : 'text-muted/70 hover:text-ink/80 hover:bg-overlay/60'
                  }`}
                >
                  <Search sx={{ fontSize: 14 }} />
                  <span className="hidden sm:inline">Research</span>
                </button>
              )}
              <RepoChip sessionId={activeSessions} variant="desktop" />
              <GitHubBranchChip
                sessionId={activeSessions}
                disabled={isStreaming || isCompacting}
                variant="desktop"
              />
              {/* Mode selector — Edit (default) | Ask | Plan | Agent */}
              <div className="relative">
                <button
                  onClick={() => setModeMenuOpen(o => !o)}
                  disabled={isStreaming || isCompacting}
                  title="Choose how the assistant responds"
                  className={`h-8 px-2.5 rounded-lg text-xs font-medium flex items-center gap-1.5 transition-colors disabled:opacity-40 ${
                    effectiveMode !== 'edit'
                      ? `${MODE_COLOR[effectiveMode].bg} ${MODE_COLOR[effectiveMode].text} hover:brightness-110`
                      : 'text-muted/70 hover:text-ink/80 hover:bg-overlay/60'
                  }`}
                >
                  {(() => { const I = MODE_META[effectiveMode].icon; return <I sx={{ fontSize: 14 }} /> })()}
                  {MODE_META[effectiveMode].label}
                  <span className="text-[9px] opacity-60 leading-none">▾</span>
                </button>
                {modeMenuOpen && (
                  <>
                    {/* click-outside backdrop */}
                    <div className="fixed inset-0 z-40" onClick={() => setModeMenuOpen(false)} />
                    <div className="absolute bottom-full left-0 mb-2 w-64 p-1.5 rounded-xl bg-surface border border-border/80 shadow-xl shadow-black/40 z-50">
                      {isOffline && (
                        <div className="flex items-center gap-1.5 px-2.5 pt-1 pb-2 mb-1 border-b border-border/50">
                          <Bolt sx={{ fontSize: 14 }} className="text-amber-400" />
                          <span className="text-[11px] font-semibold text-ink">Offline · local model</span>
                          <span className="ml-auto text-[10px] text-muted font-mono truncate max-w-[92px]">
                            {(settings?.architect_model || 'qwen').replace('ollama:', '')}
                          </span>
                        </div>
                      )}
                      {availableModes.map(m => {
                        const meta = MODE_META[m]
                        const color = MODE_COLOR[m]
                        const I = meta.icon
                        const active = effectiveMode === m
                        return (
                          <button
                            key={m}
                            onClick={() => { selectChatMode(m); setModeMenuOpen(false) }}
                            className={`w-full text-left px-2.5 py-2 rounded-lg flex items-start gap-2 transition-colors ${
                              active ? color.bg : 'hover:bg-overlay/60'
                            }`}
                          >
                            <I sx={{ fontSize: 15 }} className={active ? `${color.text} mt-0.5` : 'text-muted mt-0.5'} />
                            <span className="flex-1 min-w-0">
                              <span className={`block text-xs font-semibold ${active ? color.text : 'text-ink'}`}>{meta.label}</span>
                              <span className="block text-[11px] text-muted leading-snug">{meta.desc}</span>
                            </span>
                            {active && <span className={`w-1.5 h-1.5 rounded-full ${color.dot} mt-1.5 shrink-0`} />}
                          </button>
                        )
                      })}
                      {isOffline && (
                        <>
                          <div className="mt-1 pt-1 border-t border-border/50">
                            {(['plan', 'agent'] as ChatMode[]).map(m => {
                              const meta = MODE_META[m]
                              const I = meta.icon
                              return (
                                <div
                                  key={m}
                                  title="Requires a cloud model (Claude). Add an API key in Settings."
                                  className="w-full text-left px-2.5 py-2 rounded-lg flex items-start gap-2 opacity-45 cursor-not-allowed select-none"
                                >
                                  <I sx={{ fontSize: 15 }} className="text-muted mt-0.5" />
                                  <span className="flex-1 min-w-0">
                                    <span className="block text-xs font-semibold text-ink">{meta.label}</span>
                                    <span className="block text-[11px] text-muted leading-snug">{meta.desc}</span>
                                  </span>
                                  <span className="flex items-center gap-1 mt-0.5 shrink-0">
                                    <Lock sx={{ fontSize: 12 }} className="text-muted" />
                                    <span className="text-[9px] uppercase tracking-wide text-muted">Cloud</span>
                                  </span>
                                </div>
                              )
                            })}
                          </div>
                          <div className="px-2.5 pt-1.5 pb-1 text-[10px] text-faint leading-snug">
                            Plan &amp; Agent need a cloud model. Add an API key in Settings to enable them.
                          </div>
                        </>
                      )}
                    </div>
                  </>
                )}
              </div>
              <span className="text-[11px] text-faint ml-1 select-none">
                {hasFiles ? `${sessionFiles.length} file${sessionFiles.length > 1 ? 's' : ''} in this chat` : ''}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-[11px] text-faint mr-1 select-none">⌘↵</span>
              {isStreaming && (
                <button
                  onClick={() => {
                    const sid = useAppStore.getState().activeSessions
                    if (sid) {
                      streamOutcomeRef.current[sid] = 'stopped'
                      useAppStore.getState().setSteerPaused(sid, true)
                      abortMapRef.current.get(sid)?.abort(); abortMapRef.current.delete(sid); saveAbortedMessage(sid)
                    }
                    else stopStream(undefined)
                  }}
                  className="h-8 px-3 rounded-lg bg-danger/15 text-danger text-xs font-semibold flex items-center gap-1.5 hover:bg-danger/25 transition-colors"
                >
                  <Close sx={{ fontSize: 13 }} /> Stop
                </button>
              )}
              {isStreaming && (input.trim() || pastedBlocks.length > 0) && (
                <div className="flex items-stretch h-8 rounded-lg overflow-hidden shadow-sm shadow-accent/25">
                  <button
                    type="button"
                    onClick={() => void handleSend(undefined, 'queue')}
                    disabled={isCompacting}
                    title="Queue for after this run (⌘↵)"
                    className="px-2.5 bg-accent text-white text-[11px] font-semibold hover:bg-accent/90 disabled:opacity-50"
                  >
                    Queue
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSend(undefined, 'now')}
                    disabled={isCompacting}
                    title="Send now, at the next tool step (⌘⇧↵)"
                    className="px-2 bg-accent/80 text-white text-[11px] font-semibold border-l border-white/20 hover:bg-accent disabled:opacity-50"
                  >
                    Now
                  </button>
                </div>
              )}
              {!isStreaming && (
                <button
                  onClick={() => handleSend()}
                  disabled={(!input.trim() && pastedBlocks.length === 0) || isCompacting}
                  className={`h-8 w-8 rounded-lg flex items-center justify-center transition-all ${
                    (!input.trim() && pastedBlocks.length === 0) || isCompacting
                      ? 'text-faint cursor-not-allowed'
                      : 'bg-accent text-white hover:bg-accent active:scale-95 shadow-sm shadow-accent/25'
                  }`}
                  title="Send message"
                >
                  <Send sx={{ fontSize: 14 }} />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
      </>
      )}
    </div>
  )
}
