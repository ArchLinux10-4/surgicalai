import { FolderFileStatus } from './FolderFileStatus'
import { canInclude, isClosed, isDone, statusLabel } from '../lib/changeSet'
import { loadChangeSet, useChangeSetStore } from '../stores/changeSetStore'
import { identityError, resolveChangeFile, verifyFileRead } from '../lib/fileIdentity'
import { assertActiveFile, refreshInBackground } from '../lib/folderFiles'
import React, { useState, useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { vscDarkPlus, oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism'
import { useThemeStore } from '../stores/themeStore'
import { api, type ResolvedChange } from '../api/client'
import { TestRunnerPanel } from './TestRunnerPanel'
import { toast } from '../lib/toast'
import { saveBlob } from '../lib/saveBlob'
import type { SmartResult, QAResult, SurgicalChange } from '../types'
import { LivePreview, isVisualFile } from './LivePreview'
import { useAppStore } from '../stores/appStore'
import { qaCardState } from '../lib/qaCardState'
import { recordDiffStats, revertDiffStats } from '../lib/fileClassify'
import { acquireApplyLock, releaseApplyLock } from '../lib/fileApplyLock'
import { Cancel, CheckCircle, Close, Description, FileDownload, History, KeyboardArrowDown, KeyboardArrowRight, KeyboardArrowUp, Replay, SkipNext, Visibility, Warning } from '@mui/icons-material'
import { ApplyProgressStrip } from './ApplyProgressStrip'
import type { ApplyProgress } from '../lib/applyProgress'
import { applyStageLabel } from '../lib/applyProgress'
import { clientLog } from '../lib/clientLog'
import { buildQARetryReportText } from '../lib/qaRetryReport'
import { coveredLater, retryFailedStepsMessage } from '../lib/failedSteps'
import { cardTargets } from '../lib/proposalPreview'
import { PreviewChangesButton } from './ProposalPreview'
import { getApplyGate, provenanceEvidence } from '../lib/qaApplyPolicy'
import { parseServerUtc, relativeTimeFromServer } from '../lib/relativeTime'

const EMPTY_QA_NOTES: Record<string, any> = {}
import {
  isRealDiffChange,
  skippedStorageKey,
} from '../lib/diffChange';
import { applyChanges, applyFailureCopy, notifyApplied } from '../hooks/useApplyChange'
import { applyQaHeal } from '../api/qaHeal'
interface Props {
  result: SmartResult
  sessionId: string
  onApplied?: (filename: string, modifiedContent: string) => void
  // onRetryWithQA: automates what the user was previously doing by hand —
  // copying a failed QA report and pasting it back into chat to trigger a
  // fresh correction attempt (proven in trace 414dfaef to reliably yield a
  // better fix — that session went 2/10 -> 9/10 this way). Wired by
  // ChatPanel to its real send pathway so this is a genuine resend, not a
  // cosmetic mock.
  onRetryWithQA?: (reportText: string) => void
  supersededIds?: string[]
}

// Builds the same information a user would have copy/pasted back into chat
// after seeing a failed QA report — filename, symbol, verdict/score, and
// every concrete issue QA found — formatted as plain text so it reads
// naturally as a chat message asking for a fix.
// --- localStorage helpers for skipped state. Applied state lives on the server. ---
const skippedKey = skippedStorageKey

const loadApplied = (_sessionId: string, _changeIds: string[]): Record<string, boolean> => {
  return {}
}

function resolutionLabel(res?: ResolvedChange): string {
  if (!res) return 'Skipped'
  return ({
    dismissed: 'Dismissed', skipped: 'Skipped', superseded: 'Superseded by another change', already_applied: 'Already in your file',
  } as Record<string, string>)[res.state] || 'Closed'
}

const loadSkipped = (sessionId: string, changeIds: string[]): Record<string, boolean> => {
  const out: Record<string, boolean> = {}
  for (const id of changeIds) {
    if (localStorage.getItem(skippedKey(sessionId, id)) === '1') out[id] = true
  }
  return out
}

const saveApplied = (_sessionId: string, _changeId: string) => {}

const saveSkipped = (sessionId: string, changeId: string) => {
  try { localStorage.setItem(skippedKey(sessionId, changeId), '1') } catch {}
  // Also record it on the server so the agent and folder refresh can see it. Best effort.
  if (sessionId) api.surgical.setResolution(sessionId, changeId, 'skipped').catch(() => {})
}

/** Count added/removed lines in a unified diff — used to track per-file diff stats. */
function diffLineCounts(diff: string): { added: number; removed: number } {
  const lines = (diff || '').split('\n')
  const added = lines.filter(l => l.startsWith('+') && !l.startsWith('+++')).length
  const removed = lines.filter(l => l.startsWith('-') && !l.startsWith('---')).length
  return { added, removed }
}
// ------------------------------------------------------------------------------------------------------------------------------------------


function QABadge({ qa, compact = false }: { qa: QAResult; compact?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const popupRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ top: 0, left: 0 })
  const styles: Record<string, string> = {
    safe:    'text-success bg-success/15 border-success/30',
    warning: 'text-warning bg-warning/15 border-warning/30',
    blocked: 'text-danger bg-danger/15 border-danger/30',
    skipped: 'text-muted bg-muted/10 border-muted/30',
  }
  const icons: Record<string, string> = { safe: '✅', warning: '⚠️', blocked: '🚫', skipped: '⏭' }
  // hard_blocked (trace 414dfaef): a real blocked verdict that survived
  // every auto-retry gets a visually distinct badge from a routine
  // warning/skipped/borderline advisory, so it doesn't blend in as "just
  // another small yellow badge" the way the 2/10 case did.
  const verdict = qa.verdict || 'skipped'
  const color = qa.hard_blocked ? 'text-danger bg-danger/25 border-danger/50 font-bold' : (styles[verdict] || styles.skipped)
  const icon = qa.hard_blocked ? '⛔' : (icons[verdict] || '⏭')
  const score = qa.qa_score != null ? ` ${qa.qa_score}/10` : ''
  const verdictLabel = qa.hard_blocked ? 'Blocked' : verdict.charAt(0).toUpperCase() + verdict.slice(1)
  const label = verdict === 'skipped' && !(compact && qa.hard_blocked)
    ? 'QA not run'
    : compact ? `QA · ${verdictLabel}${score}` : `QA ${icon}${score}`
  const issues = [
    ...(qa.import_issues || []),
    ...(qa.downstream_risks || []),
    ...(qa.type_errors || []),
    ...(qa.logic_errors || []),
    ...(qa.plan_deviation ? [qa.plan_deviation] : []),
  ].filter(Boolean)

  const handleToggle = () => {
    if (!expanded && btnRef.current) {
      const rect = btnRef.current.getBoundingClientRect()
      const POPUP_W = 420
      const MARGIN = 12
      // Right-align popup with button's right edge; clamp so it never leaves viewport
      const rawLeft = rect.right - POPUP_W
      const clampedLeft = Math.min(rawLeft, window.innerWidth - POPUP_W - MARGIN)
      const left = Math.max(MARGIN, clampedLeft)
      setPos({ top: rect.bottom + 6, left })
    }
    setExpanded(e => !e)
  }

  useEffect(() => {
    if (!expanded) return
    const handler = (e: MouseEvent) => {
      if (
        btnRef.current && !btnRef.current.contains(e.target as Node) &&
        popupRef.current && !popupRef.current.contains(e.target as Node)
      ) setExpanded(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [expanded])

  return (
    <span>
      <button
        ref={btnRef}
        onClick={handleToggle}
        className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border cursor-pointer ${color}`}
        title={qa.summary}
      >
        {label}
      </button>
      {expanded && createPortal(
        <div
          ref={popupRef}
          style={{ position: 'fixed', top: pos.top, left: pos.left, zIndex: 9999, background: 'rgb(var(--c-surface))', width: 420, maxHeight: `calc(100vh - ${pos.top + 16}px)`, overflowY: 'scroll' }}
          className="border border-border rounded-lg shadow-2xl p-4 text-[12px]"
        >
          <div className="flex items-center justify-between mb-2">
            <span className="font-semibold text-ink">QA Report</span>
            <button onClick={() => setExpanded(false)} className="text-muted hover:text-ink">✕</button>
          </div>
          <p className="text-muted mb-2">{qa.summary || 'No summary'}</p>
          {(() => {
            const gate = getApplyGate(qa)
            if (gate.kind === 'allowed') return null
            return (
              <div className={`mb-2 px-2 py-1.5 rounded border text-[11px] ${
                gate.kind === 'hard_stop'
                  ? 'border-danger/40 bg-danger/10 text-danger'
                  : 'border-warning/40 bg-warning/10 text-warning'
              }`}>
                <div className="font-semibold mb-0.5">
                  {gate.kind === 'hard_stop' ? 'Machine-verified failure — you can still apply' : 'LLM QA only — Apply requires acknowledgment'}
                </div>
                <div>{gate.reasons.join(' · ')}</div>
              </div>
            )
          })()}
          {qa.hard_blocked && (
            <p className="text-danger font-semibold mb-2">
              ⛔ Still blocked after every auto-fix attempt — this diff was NOT applied.
              {qa.regression_detected && ' An earlier attempt made it worse and was reverted automatically.'}
            </p>
          )}
          {issues.length > 0 && (
            <ul className="space-y-1">
              {issues.map((issue, i) => (
                <li key={i} className="flex gap-1.5 text-warning">
                  <span>•</span><span>{issue}</span>
                </li>
              ))}
            </ul>
          )}
          {qa.skipped_reason && (
            <p className="text-muted mt-1 italic">
              {({
                plan_build: 'Plan builds are checked after the build.',
                off: 'QA is turned off in settings.',
                over_budget: 'The time limit was reached before QA could run.',
                error: 'QA could not run.',
              } as Record<string, string>)[qa.skipped_reason] || qa.skipped_reason}
            </p>
          )}
        </div>,
        document.body
      )}
    </span>
  )
}

function BlastRadius({ change }: { change: any }) {
  const [open, setOpen] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const popupRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ top: 0, left: 0 })
  const risks: string[] = [
    ...(change.qa_result?.downstream_risks || []),
    ...(change.qa_result?.import_issues || []),
    ...(change.qa_result?.type_errors || []),
  ].filter(Boolean)

  const handleToggle = () => {
    if (!open && btnRef.current) {
      const rect = btnRef.current.getBoundingClientRect()
      const POPUP_W = 420
      const MARGIN = 12
      // Right-align popup with button's right edge; clamp so it never leaves viewport
      const rawLeft = rect.right - POPUP_W
      const clampedLeft = Math.min(rawLeft, window.innerWidth - POPUP_W - MARGIN)
      const left = Math.max(MARGIN, clampedLeft)
      setPos({ top: rect.bottom + 6, left })
    }
    setOpen(o => !o)
  }

  useEffect(() => {
    if (!open) return
    const handler = (e: MouseEvent) => {
      if (
        btnRef.current && !btnRef.current.contains(e.target as Node) &&
        popupRef.current && !popupRef.current.contains(e.target as Node)
      ) setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [open])

  // Must stay below every hook: the early card has no risks and the QA/heal
  // update adds them, so returning before useEffect changes the hook count
  // between renders (React error #310 white-screens the app).
  if (!risks.length) return null

  return (
    <span>
      <button
        ref={btnRef}
        onClick={handleToggle}
        className="text-[11px] font-semibold px-2 py-0.5 rounded-full border text-warning bg-warning/10 border-warning/30 cursor-pointer"
        title="Blast radius"
      >
        🎯 {risks.length} risk{risks.length !== 1 ? 's' : ''}
      </button>
      {open && createPortal(
        <div
          ref={popupRef}
          style={{ position: 'fixed', top: pos.top, left: pos.left, zIndex: 9999, background: 'rgb(var(--c-surface))', width: 420, maxHeight: `calc(100vh - ${pos.top + 16}px)`, overflowY: 'scroll' }}
          className="border border-border rounded-lg shadow-2xl p-4 text-[12px]"
        >
          <div className="flex items-center justify-between mb-2">
            <span className="font-semibold text-warning">🎯 Blast Radius</span>
            <button onClick={() => setOpen(false)} className="text-muted hover:text-ink">×</button>
          </div>
          <ul className="space-y-1">
            {risks.map((r, i) => (
              <li key={i} className="flex gap-1.5 text-warning text-[11px]">
                <span>•</span><span>{r}</span>
              </li>
            ))}
          </ul>
        </div>,
        document.body
      )}
    </span>
  )
}

function ConfidenceBadge({ change, compact = false }: { change: any; compact?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const popupRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ top: 0, left: 0 })

  const score: number = change?.confidence
  const color = score >= 8 ? 'text-success bg-success/15 border-success/30'
    : score >= 6 ? 'text-warning bg-warning/15 border-warning/30'
    : 'text-danger bg-danger/15 border-danger/30'
  const label = score >= 8 ? 'High' : score >= 6 ? 'Medium' : 'Low'

  const meaning = score >= 8
    ? 'High — the editor is confident this change is correct and complete.'
    : score >= 6
      ? 'Medium — the change looks right but a quick review is recommended before applying.'
      : 'Low — review carefully before applying; the editor is not certain this is fully correct.'

  const description: string = (change?.description || '').trim()
  const notes: string[] = Array.isArray(change?.surgeon_notes)
    ? change.surgeon_notes.filter(Boolean)
    : []

  const handleToggle = () => {
    if (!expanded && btnRef.current) {
      const rect = btnRef.current.getBoundingClientRect()
      const POPUP_W = 420
      const MARGIN = 12
      // Right-align popup with button's right edge; clamp so it never leaves viewport
      const rawLeft = rect.right - POPUP_W
      const clampedLeft = Math.min(rawLeft, window.innerWidth - POPUP_W - MARGIN)
      const left = Math.max(MARGIN, clampedLeft)
      setPos({ top: rect.bottom + 6, left })
    }
    setExpanded(e => !e)
  }

  useEffect(() => {
    if (!expanded) return
    const handler = (e: MouseEvent) => {
      if (
        btnRef.current && !btnRef.current.contains(e.target as Node) &&
        popupRef.current && !popupRef.current.contains(e.target as Node)
      ) setExpanded(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [expanded])

  // Must stay below every hook: the early card has no confidence and the
  // heal update adds it, so returning before useEffect changes the hook count
  // between renders (React error #310 white-screens the app).
  if (typeof change?.confidence !== 'number') return null

  return (
    <span>
      <button
        ref={btnRef}
        onClick={handleToggle}
        className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border cursor-pointer ${color}`}
        title="How confident the editor is in this change — click for details"
      >
        {compact ? `Editor ${score}/10` : `${label} ${score}/10`}
      </button>
      {expanded && createPortal(
        <div
          ref={popupRef}
          style={{ position: 'fixed', top: pos.top, left: pos.left, zIndex: 9999, background: 'rgb(var(--c-surface))', width: 420, maxHeight: `calc(100vh - ${pos.top + 16}px)`, overflowY: 'scroll' }}
          className="border border-border rounded-lg shadow-2xl p-4 text-[12px]"
        >
          <div className="flex items-center justify-between mb-2">
            <span className="font-semibold text-ink">Confidence — {label} ({score}/10)</span>
            <button onClick={() => setExpanded(false)} className="text-muted hover:text-ink">✕</button>
          </div>
          <p className="text-muted mb-2">{meaning}</p>
          <p className="text-muted/80 mb-2 text-[11px] italic">
            This is the editor's own score for this edit. After QA runs it is replaced by the QA score.
          </p>
          {description && (
            <div className="mb-2">
              <span className="font-semibold text-ink block mb-1">Why this change</span>
              <p className="text-muted">{description}</p>
            </div>
          )}
          {notes.length > 0 && (
            <div className="mb-1">
              <span className="font-semibold text-ink block mb-1">Editor notes</span>
              <ul className="space-y-1">
                {notes.map((n, i) => (
                  <li key={i} className="flex gap-1.5 text-muted">
                    <span>•</span><span>{n}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {score < 7 && (
            <p className="text-warning mt-1 text-[11px]">
              Below the auto-apply comfort threshold (7/10) — flagged for review.
            </p>
          )}
        </div>,
        document.body
      )}
    </span>
  )
}

/** Parse the first @@ hunk header to get the starting line number in the new file */
function parseDiffStartLine(diff: string): number | null {
  const match = diff.match(/@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
  return match ? parseInt(match[1], 10) : null
}

const QA_VERDICT_RANK: Record<string, number> = { blocked: 3, warning: 2, skipped: 1, safe: 0 }

/** Select the header QA and Editor badges and collect risks across the summarized edits. */
function summarizeFileReview(changes: SurgicalChange[], qaFor: (change: SurgicalChange) => QAResult | undefined) {
  const severity = (qa: QAResult) => qa.hard_blocked ? 4 : (QA_VERDICT_RANK[qa.verdict] ?? QA_VERDICT_RANK.skipped)
  let worstQa: QAResult | undefined
  let lowestConfidence: SurgicalChange | undefined
  let checkedCount = 0
  const risks = new Set<string>()

  for (const change of changes) {
    if (typeof change.confidence === 'number' &&
        (lowestConfidence?.confidence == null || change.confidence < lowestConfidence.confidence)) {
      lowestConfidence = change
    }

    const qa = qaFor(change)
    if (!qa) continue
    checkedCount++
    if (!worstQa || severity(qa) > severity(worstQa) ||
        (severity(qa) === severity(worstQa) && (qa.qa_score ?? Infinity) < (worstQa.qa_score ?? Infinity))) {
      worstQa = qa
    }

    const symbol = change.symbol?.full_path || change.symbol?.name || 'change'
    const prefix = changes.length > 1 ? `${symbol}: ` : ''
    for (const risk of [...(qa.downstream_risks || []), ...(qa.import_issues || []), ...(qa.type_errors || [])]) {
      if (risk) risks.add(prefix + risk)
    }
  }

  return { worstQa, lowestConfidence, risks: Array.from(risks), checkedCount }
}

// ── Language detection from file extension ─────────────────────────────────
const EXT_TO_LANG: Record<string, string> = {
  py: 'python', js: 'javascript', jsx: 'jsx', ts: 'typescript', tsx: 'tsx',
  go: 'go', rs: 'rust', java: 'java', cpp: 'cpp', cc: 'cpp', c: 'c',
  cs: 'csharp', rb: 'ruby', php: 'php', swift: 'swift', kt: 'kotlin',
  sh: 'bash', bash: 'bash', zsh: 'bash', json: 'json', yaml: 'yaml',
  yml: 'yaml', toml: 'toml', md: 'markdown', html: 'markup', htm: 'markup', css: 'css',
  scss: 'scss', sql: 'sql', xml: 'xml',
}

function getLangFromFilename(filename: string): string {
  const ext = filename.split('.').pop()?.toLowerCase() || ''
  return EXT_TO_LANG[ext] || 'text'
}

// ── collapseDiff: trim context lines to +-CONTEXT around changes ─────────────
const DIFF_CONTEXT_LINES = 5

function collapseDiff(diff: string): { display: string; hiddenCount: number } {
  const lines = diff.split('\n')
  const changed = new Set<number>()
  lines.forEach((line, i) => {
    const isAdd    = line.startsWith('+') && !line.startsWith('+++')
    const isRemove = line.startsWith('-') && !line.startsWith('---')
    if (isAdd || isRemove) changed.add(i)
  })
  if (changed.size === 0) return { display: diff, hiddenCount: 0 }

  // Build visible set
  const visible = new Set<number>()
  lines.forEach((line, i) => {
    const isMeta = line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')
    const isChange = (line.startsWith('+') && !line.startsWith('+++')) ||
                     (line.startsWith('-') && !line.startsWith('---'))
    if (isMeta || isChange) { visible.add(i); return }
    for (const ci of changed) {
      if (Math.abs(i - ci) <= DIFF_CONTEXT_LINES) { visible.add(i); break }
    }
  })

  const hiddenCount = lines.length - visible.size
  if (hiddenCount <= DIFF_CONTEXT_LINES) return { display: diff, hiddenCount: 0 }

  // Build collapsed string — runs of visible lines separated by @@ ...N lines... @@
  const result: string[] = []
  let i = 0
  while (i < lines.length) {
    if (visible.has(i)) {
      result.push(lines[i]); i++
    } else {
      let gapStart = i
      while (i < lines.length && !visible.has(i)) i++
      result.push(`@@ ...${i - gapStart} unchanged lines... @@`)
    }
  }
  return { display: result.join('\n'), hiddenCount }
}

// ── DiffBlock: GitHub-style dual-gutter diff renderer ─────────────────────
type DiffRowType = 'add' | 'remove' | 'context' | 'hunk' | 'header'
interface DiffRow {
  type: DiffRowType
  oldLine: number | null
  newLine: number | null
  code: string
}

function parseDiffRows(raw: string): DiffRow[] {
  const rows: DiffRow[] = []
  let oldLine = 0
  let newLine = 0
  for (const line of raw.split('\n')) {
    if (line.startsWith('---') || line.startsWith('+++')) {
      rows.push({ type: 'header', oldLine: null, newLine: null, code: line })
    } else if (line.startsWith('@@')) {
      const m = line.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
      if (m) { oldLine = parseInt(m[1], 10); newLine = parseInt(m[2], 10) }
      rows.push({ type: 'hunk', oldLine: null, newLine: null, code: line })
    } else if (line.startsWith('+')) {
      rows.push({ type: 'add', oldLine: null, newLine: newLine, code: line.slice(1) })
      newLine++
    } else if (line.startsWith('-')) {
      rows.push({ type: 'remove', oldLine: oldLine, newLine: null, code: line.slice(1) })
      oldLine++
    } else {
      if (line === '' && rows.length > 0 && rows[rows.length - 1].code === '') continue
      rows.push({ type: 'context', oldLine: oldLine, newLine: newLine, code: line })
      oldLine++; newLine++
    }
  }
  return rows
}

function DiffBlock({ diff, language: _language }: { diff: string; language: string }) {
  const { theme } = useThemeStore()
  const isLight = theme === 'light'
  const [showAll, setShowAll] = useState(false)

  const { display: displayDiff, hiddenCount: hiddenLineCount } = showAll
    ? { display: diff, hiddenCount: 0 }
    : collapseDiff(diff)

  const rows = parseDiffRows(displayDiff)

  const tk = {
    add: {
      rowBg:    isLight ? 'rgba(26,127,55,0.10)'   : 'rgba(74,222,128,0.09)',
      gutterBg: isLight ? 'rgba(26,127,55,0.18)'   : 'rgba(74,222,128,0.16)',
      numClr:   isLight ? '#16a34a'                : '#4ade80',
      codeClr:  isLight ? '#14532d'                : '#bbf7d0',
      marker:   isLight ? '#16a34a'                : '#4ade80',
    },
    remove: {
      rowBg:    isLight ? 'rgba(207,34,46,0.09)'   : 'rgba(248,113,113,0.09)',
      gutterBg: isLight ? 'rgba(207,34,46,0.17)'   : 'rgba(248,113,113,0.16)',
      numClr:   isLight ? '#dc2626'                : '#f87171',
      codeClr:  isLight ? '#7f1d1d'                : '#fecaca',
      marker:   isLight ? '#dc2626'                : '#f87171',
    },
    hunk: {
      rowBg:    isLight ? 'rgba(9,105,218,0.07)'   : 'rgba(96,165,250,0.07)',
      gutterBg: isLight ? 'rgba(9,105,218,0.13)'   : 'rgba(96,165,250,0.13)',
      numClr:   isLight ? '#0969da'                : '#60a5fa',
      codeClr:  isLight ? '#0969da'                : '#93c5fd',
      marker:   '' as string,
    },
    context: {
      rowBg:    'transparent' as string,
      gutterBg: isLight ? 'rgba(0,0,0,0.03)'       : 'rgba(255,255,255,0.03)',
      numClr:   isLight ? '#94a3b8'                : '#475569',
      codeClr:  isLight ? '#1e293b'                : '#e2e8f0',
      marker:   'transparent' as string,
    },
    header: {
      rowBg:    isLight ? 'rgba(0,0,0,0.04)'       : 'rgba(255,255,255,0.04)',
      gutterBg: isLight ? 'rgba(0,0,0,0.04)'       : 'rgba(255,255,255,0.04)',
      numClr:   isLight ? '#94a3b8'                : '#475569',
      codeClr:  isLight ? '#64748b'                : '#94a3b8',
      marker:   'transparent' as string,
    },
  }

  const mono: React.CSSProperties = {
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
    fontSize: '12px',
    lineHeight: '1.65',
  }

  return (
    <div style={{ overflowX: 'auto' }}>
      <div style={{ ...mono, minWidth: 0 }}>
        {rows.map((row, i) => {
          const t = tk[row.type]
          const marker = row.type === 'add' ? '+' : row.type === 'remove' ? '-' : ' '

          if (row.type === 'hunk') {
            const ctxMatch = row.code.match(/@@ [^@]+ @@ (.+)/)
            const ctx = ctxMatch?.[1]?.trim()
            return (
              <div key={i} style={{ display: 'flex', backgroundColor: t.rowBg }}>
                <span style={{ width: 44, minWidth: 44, textAlign: 'right', padding: '0 8px', backgroundColor: t.gutterBg, color: t.numClr, userSelect: 'none' }}>...</span>
                <span style={{ width: 44, minWidth: 44, textAlign: 'right', padding: '0 8px', backgroundColor: t.gutterBg, color: t.numClr, userSelect: 'none' }}>...</span>
                <span style={{ width: 18, minWidth: 18, textAlign: 'center', padding: '0 2px', userSelect: 'none' }} />
                <span style={{ flex: 1, padding: '0 10px', color: t.codeClr, whiteSpace: 'pre' }}>
                  {row.code}
                  {ctx && <span style={{ color: isLight ? '#94a3b8' : '#64748b', fontStyle: 'italic', marginLeft: 8 }}>{ctx}</span>}
                </span>
              </div>
            )
          }

          if (row.type === 'header') {
            return (
              <div key={i} style={{ display: 'flex', backgroundColor: t.rowBg }}>
                <span style={{ width: 44, minWidth: 44, backgroundColor: t.gutterBg }} />
                <span style={{ width: 44, minWidth: 44, backgroundColor: t.gutterBg }} />
                <span style={{ width: 18, minWidth: 18 }} />
                <span style={{ flex: 1, padding: '0 10px', color: t.codeClr, whiteSpace: 'pre', fontStyle: 'italic' }}>{row.code}</span>
              </div>
            )
          }

          return (
            <div key={i} style={{ display: 'flex', backgroundColor: t.rowBg }}>
              <span style={{ width: 44, minWidth: 44, textAlign: 'right', padding: '0 8px', backgroundColor: t.gutterBg, color: t.numClr, userSelect: 'none' }}>
                {row.oldLine !== null ? row.oldLine : ''}
              </span>
              <span style={{ width: 44, minWidth: 44, textAlign: 'right', padding: '0 8px', backgroundColor: t.gutterBg, color: t.numClr, userSelect: 'none' }}>
                {row.newLine !== null ? row.newLine : ''}
              </span>
              <span style={{ width: 18, minWidth: 18, textAlign: 'center', padding: '0 2px', color: t.marker, userSelect: 'none', fontWeight: 700 }}>
                {marker}
              </span>
              <span style={{ flex: 1, padding: '0 10px', color: t.codeClr, whiteSpace: 'pre' }}>
                {row.code}
              </span>
            </div>
          )
        })}
      </div>

      {!showAll && hiddenLineCount > DIFF_CONTEXT_LINES && (
        <button
          onClick={() => setShowAll(true)}
          className="w-full text-center text-xs py-1 text-muted hover:text-foreground border-t border-border/30 hover:bg-surface/50 transition-colors"
        >
          Show {hiddenLineCount} unchanged lines &#x2193;
        </button>
      )}
      {showAll && hiddenLineCount > DIFF_CONTEXT_LINES && (
        <button
          onClick={() => setShowAll(false)}
          className="w-full text-center text-xs py-1 text-muted hover:text-foreground border-t border-border/30 hover:bg-surface/50 transition-colors"
        >
          Collapse unchanged lines &#x2191;
        </button>
      )}
    </div>
  )
}

function FileChangeCard({ filename, fileData, sessionId, onApplied, onChangeApplied, onRetryWithQA, supersededIds = [], qaStatus = '' }: {
  filename: string
  fileData: { filename: string; file_id: string; changes: any[] }
  sessionId: string
  onApplied?: (filename: string, content: string) => void
  onChangeApplied?: (delta?: number) => void
  onRetryWithQA?: (reportText: string) => void
  supersededIds?: string[]
  qaStatus?: string
}) {
  // Filter ghost diffs first — do this before any state so IDs are stable
  const liveHeals = useAppStore(s => s.qaHeals?.[sessionId] ?? EMPTY_QA_NOTES)
  const realChanges = fileData.changes.filter(isRealDiffChange).map((c: any) => applyQaHeal(c, liveHeals[c.id]))
  const liveNotes = useAppStore(s => s.qaNotes[sessionId] ?? EMPTY_QA_NOTES)
  const liveProgress = useAppStore(s => s.qaProgress?.[sessionId] ?? EMPTY_QA_NOTES)
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (qaStatus !== 'pending') return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [qaStatus])

  const changeIds = realChanges.map((c: any) => c.id)

  // Checkbox: all checked by default except QA hard-stops / unacked LLM blocks
  const [checked, setChecked] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(
      realChanges.map((c: any) => {
        const gate = getApplyGate(c.qa_result)
        if (gate.kind === 'ack_required') return [c.id, false]
        return [c.id, c.qa_result?.verdict !== 'blocked']
      })
    )
  )
  // LLM-only blocks require an explicit per-change acknowledgment before Apply.
  const [llmAck, setLlmAck] = useState<Record<string, boolean>>({})

  // Diff expand/collapse per change — collapsed by default
  const [diffExpanded, setDiffExpanded] = useState<Record<string, boolean>>({})

  // File body collapsed by default (Cursor-like dense row). Expand to review
  // change list / diffs; Apply stays available on the collapsed header.
  const [fileExpanded, setFileExpanded] = useState(false)

  // Preview toggle — one per file, not per change (Live Preview renders the whole file)
  const [showFilePreview, setShowFilePreview] = useState(false)

  const sessionFilesForId = useAppStore(s => s.sessionFiles)
  const folderFile = resolveChangeFile(sessionFilesForId, sessionId, filename, fileData)
  const effectiveFileId = folderFile?.id || ''
  useEffect(() => {
    if (!effectiveFileId) return
    const onFocus = (ev: Event) => {
      const detail = (ev as CustomEvent).detail
      if (detail?.fileId !== effectiveFileId) return
      setFileExpanded(true)
      const el = document.getElementById(`diff-${effectiveFileId}`)
      el?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }
    window.addEventListener('sai-focus-file', onFocus)
    return () => window.removeEventListener('sai-focus-file', onFocus)
  }, [effectiveFileId])
  const [applying, setApplying] = useState(false)
  const [fileError, setFileError] = useState('')
  const [applyProgress, setApplyProgress] = useState<ApplyProgress | null>(null)
  const [applyStartedAt, setApplyStartedAt] = useState(0)
  // Cmd+Y ownership: every FileChangeCard used to register a global
  // keydown that all clicked document.querySelector('[data-apply-btn]') —
  // with N file cards that fired N times and raced the apply lock.
  // Only the card that owns the first enabled apply button handles Cmd+Y.
  const applyBtnRef = useRef<HTMLButtonElement | null>(null)
  const [undoing, setUndoing] = useState<Record<string, boolean>>({})
  const snapshot = useChangeSetStore(s => s.bySession[sessionId])
  useEffect(() => { if (!useChangeSetStore.getState().bySession[sessionId]) void loadChangeSet(sessionId) }, [sessionId])
  const serverChanges = React.useMemo(
    () => Object.fromEntries((snapshot?.changes || []).map(c => [c.id, c])),
    [snapshot],
  )
  const includeChange = (changeId: string) => {
    api.surgical.clearResolution(sessionId, changeId).catch(() => {})
      .then(() => api.changes.include(sessionId, [changeId]))
      .then(() => { try { localStorage.removeItem(skippedKey(sessionId, changeId)) } catch {} })
      .then(() => {
        setSkipped(p => { const n = { ...p }; delete n[changeId]; return n })
        setResolved(p => { const n = { ...p }; delete n[changeId]; return n })
        setChecked(p => ({ ...p, [changeId]: true }))
        notifyApplied()
        return loadChangeSet(sessionId)
      })
      .catch(() => toast.error('Could not include that change. Try again.'))
  }
  const [localApplied, setApplied] = useState<Record<string, boolean>>(() =>
    loadApplied(sessionId, changeIds)
  )
  const [localSkipped, setSkipped] = useState<Record<string, boolean>>(() =>
    loadSkipped(sessionId, changeIds)
  )
  const applied: Record<string, boolean> = { ...localApplied }
  const skipped: Record<string, boolean> = { ...localSkipped }
  for (const id of changeIds) {
    const known = serverChanges[id]
    if (!known) continue
    applied[id] = isDone(known.status)
    skipped[id] = isClosed(known.status)
  }
  // Server-side resolutions for this card's changes (dismissed, superseded, already in the file).
  const [resolved, setResolved] = useState<Record<string, ResolvedChange>>({})
  const applyResolved = (rows: ResolvedChange[] | undefined) => {
    const mine = (rows || []).filter(r => changeIds.includes(r.id))
    if (!mine.length) return
    setResolved(prev => ({ ...prev, ...Object.fromEntries(mine.map(r => [r.id, r])) }))
    setSkipped(prev => ({ ...prev, ...Object.fromEntries(mine.map(r => [r.id, true])) }))
  }
  const dismissChange = (changeId: string) => {
    const row: ResolvedChange = { id: changeId, state: 'dismissed', by: 'user', reason: '' }
    applyResolved([row])
    setChecked(p => ({ ...p, [changeId]: false }))
    clientLog('client_change_dismissed', { filename, changeId }, sessionId)
    api.surgical.setResolution(sessionId, changeId, 'dismissed')
      .then(() => notifyApplied())
      .catch(() => toast.error('Could not save the dismissal. It will come back after a refresh.'))
  }
  // For a flagged pending change: does the app already see its code in the file or inside an applied change?
  const [proofs, setProofs] = useState<Record<string, { proven: boolean; reason: string }>>({})
  const [originalCode, setOriginalCode] = useState<string>('')
  const [modifiedCode, setModifiedCode] = useState<string | undefined>(undefined)
  const [previewKey, setPreviewKey] = useState(0)
  const [showHistory, setShowHistory] = useState(false)
  const [versions, setVersions] = useState<{ id: string; lines: number; symbol_count: number; label: string; created_at: string }[] | null>(null)
  const [loadingVersions, setLoadingVersions] = useState(false)
  const [restoringId, setRestoringId] = useState<string | null>(null)
  const [armedVersionId, setArmedVersionId] = useState<string | null>(null)
  const [armCountdown, setArmCountdown] = useState(0)
  const armIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const armTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const historyWasOpen = useRef(false)

  // Pre-fetch original file content so Preview works before Apply
  useEffect(() => {
    if (!effectiveFileId || !isVisualFile(filename)) return
    api.sessionFiles.get(sessionId, effectiveFileId)
      .then(f => setOriginalCode(f.content))
      .catch(() => {})
  }, [sessionId, effectiveFileId, filename])

  // Load applied state from backend DB on mount (survives page refresh, cross-browser)
  useEffect(() => {
    if (!sessionId) return
    api.surgical.getApplied(sessionId)
      .then(({ applied_ids, resolved: resolvedRows }) => {
        const fromDB: Record<string, boolean> = {}
        for (const id of applied_ids) {
          if (changeIds.includes(id)) fromDB[id] = true
        }
        if (Object.keys(fromDB).length > 0) {
          // DB overrides localStorage so a later refresh cannot be overwritten by a stale local false
          setApplied(prev => ({ ...prev, ...fromDB }))
        }
        applyResolved(resolvedRows)
      })
      .catch(() => {})
  }, [sessionId]) // eslint-disable-line react-hooks/exhaustive-deps


  // Re-sync applied state when Apply All fires from ChatPanel
  useEffect(() => {
    const refresh = () => {
      if (!sessionId) return
      api.surgical.getApplied(sessionId)
        .then(({ applied_ids, resolved: resolvedRows }) => {
          const fromDB: Record<string, boolean> = {}
          for (const id of applied_ids) {
            if (changeIds.includes(id)) fromDB[id] = true
          }
          if (Object.keys(fromDB).length > 0) setApplied(prev => ({ ...prev, ...fromDB }))
          applyResolved(resolvedRows)
        })
        .catch(() => {})
    }
    window.addEventListener('sai-applied-refresh', refresh)
    return () => window.removeEventListener('sai-applied-refresh', refresh)
  }, [sessionId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Ask the server about each flagged pending change once (read-only). A proven one shows
  // "already in your file" instead of the acknowledgement box.
  const flaggedKey = realChanges
    .filter((c: any) => !applied[c.id] && !skipped[c.id] && (liveNotes[c.id] || c.qa_result)?.verdict === 'blocked')
    .map((c: any) => c.id).join(',')
  useEffect(() => {
    if (!sessionId || !flaggedKey) return
    for (const id of flaggedKey.split(',')) {
      if (proofs[id]) continue
      api.surgical.changeProof(sessionId, id)
        .then(r => setProofs(p => ({ ...p, [id]: { proven: !!r.proven, reason: r.reason || '' } })))
        .catch(() => {})
    }
  }, [sessionId, flaggedKey]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (!((e.metaKey || e.ctrlKey) && (e.key === 'y' || e.key === 'Y'))) return
      const mine = applyBtnRef.current
      if (!mine || mine.disabled) return
      const firstEnabled = document.querySelector<HTMLButtonElement>('[data-apply-btn]:not(:disabled)')
      if (firstEnabled !== mine) return
      e.preventDefault()
      clientLog('diff_apply_cmd_y', { filename }, sessionId)
      mine.click()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [filename, sessionId])

  useEffect(() => () => {
    if (armIntervalRef.current) { clearInterval(armIntervalRef.current); armIntervalRef.current = null }
    if (armTimeoutRef.current) { clearTimeout(armTimeoutRef.current); armTimeoutRef.current = null }
  }, [])

  useEffect(() => {
    if (showHistory) {
      historyWasOpen.current = true
      return
    }
    if (!historyWasOpen.current) return
    historyWasOpen.current = false
    if (armIntervalRef.current) { clearInterval(armIntervalRef.current); armIntervalRef.current = null }
    if (armTimeoutRef.current) { clearTimeout(armTimeoutRef.current); armTimeoutRef.current = null }
    setArmedVersionId(null)
    setArmCountdown(0)
  }, [showHistory])

  const langFromFilename = getLangFromFilename(filename)

  if (realChanges.length === 0) return null

  // Pending = not yet applied AND not skipped
  const pendingChanges = realChanges.filter((c: any) => !applied[c.id] && !skipped[c.id])
  // Selected = pending + checked + not apply-locked (hard-stop / unacked LLM)
  const qaFor = (c: any) => liveNotes[c.id] || c.qa_result
  // While the review is running a change has no result yet. That is not
  // "allowed": the reviewer has not read it and the builder may still fix it.
  const gateFor = (c: any) => getApplyGate(qaFor(c), { qaPending: qaStatus === 'pending' })
  const reviewPending = pendingChanges.some((c: any) => gateFor(c).kind === 'pending')
  const summaryChanges = pendingChanges.length ? pendingChanges : realChanges
  const { worstQa, lowestConfidence: lowestConfChange, risks, checkedCount } = summarizeFileReview(summaryChanges, qaFor)
  const reviewQa = worstQa && checkedCount > 1 ? {
    ...worstQa,
    summary: `QA results for ${checkedCount} of ${summaryChanges.length} edits. Showing the worst verdict.${worstQa.summary ? ` ${worstQa.summary}` : ''}`,
  } : worstQa
  const reviewRiskQa = reviewQa ? { ...reviewQa, downstream_risks: risks, import_issues: [], type_errors: [] } : undefined
  const selectedChanges = pendingChanges.filter((c: any) => {
    if (!checked[c.id]) return false
    const gate = gateFor(c)
    if (gate.kind === 'pending') return false
    if (gate.kind === 'ack_required' && !llmAck[c.id]) return false
    return true
  })
  const allApplied = realChanges.every((c: any) => applied[c.id] || skipped[c.id])

  // Aggregate +/- for the collapsed file row (screenshot clutter was open rows
  // with per-change stats always visible).
  let fileAddCount = 0
  let fileRemoveCount = 0
  for (const c of realChanges) {
    for (const l of (c.diff || '').split('\n')) {
      if (l.startsWith('+') && !l.startsWith('+++')) fileAddCount++
      else if (l.startsWith('-') && !l.startsWith('---')) fileRemoveCount++
    }
  }

  const getProposedCode = (change: any): string => {
    if (!originalCode) return '// Loading preview...'
    const orig = change.original_code
    const next = change.new_code
    if (!orig || !next) return originalCode
    const idx = originalCode.indexOf(orig)
    if (idx === -1) return originalCode
    return originalCode.slice(0, idx) + next + originalCode.slice(idx + orig.length)
  }

  const markApplied = (changeId: string, diff?: string) => {
    saveApplied(sessionId, changeId)
    setApplied(p => ({ ...p, [changeId]: true }))
    setSkipped(p => { const n = { ...p }; delete n[changeId]; return n })
    // Persist to backend DB so applied state survives page refresh. Returns the
    // promise so callers can await it before telling ApplyAllButton to re-check —
    // otherwise the re-check GET can race ahead of this POST and read stale
    // (unapplied) state, leaving "Apply All" stuck visible forever.
    const persisted = sessionId
      ? api.surgical.markApplied(sessionId, changeId).catch(() => {})
      : Promise.resolve()
    // Track lines added/removed for this file — powers the diff-stats badge in the file drawer
    if (diff) {
      const { added, removed } = diffLineCounts(diff)
      recordDiffStats(effectiveFileId, added, removed)
    }
    onChangeApplied?.()
    return persisted
  }

  // Apply all selected changes in one call
  const handleApplySelected = async () => {
    if (!effectiveFileId || applying || selectedChanges.length === 0) return
    setFileError('')
    // Defense in depth — never apply machine hard-stops or unacked LLM blocks
    // even if UI state desyncs.
    for (const ch of selectedChanges) {
      const gate = gateFor(ch)
      if (gate.kind === 'pending') {
        clientLog('qa_apply_rejected_review_pending', { filename, changeId: ch.id }, sessionId)
        toast.error('Wait for the review to finish before applying.')
        return
      }
      if (gate.kind === 'ack_required' && !llmAck[ch.id]) {
        clientLog('qa_apply_rejected_needs_ack', {
          filename, changeId: ch.id, sources: gate.sources,
        }, sessionId)
        toast.error('Acknowledge the LLM QA finding before applying this change.')
        return
      }
    }
    // Mutual exclusion with the global "Apply All" bar (and other diff cards
    // for the same file) — see fileApplyLock.ts for the proven race this
    // closes. When nothing else is applying this file (the normal case),
    // this acquires instantly and every line below runs exactly as before.
    if (!acquireApplyLock(effectiveFileId)) {
      clientLog('diff_apply_lock_busy', {
        filename,
        fileId: effectiveFileId,
        changeCount: selectedChanges.length,
        fileExpanded,
      }, sessionId)
      setFileError('This file is being applied elsewhere right now — please wait a moment and try again')
      return
    }
    const n = selectedChanges.length
    const started = Date.now()
    clientLog('diff_apply_started', {
      filename,
      fileId: effectiveFileId,
      changeCount: n,
      fileExpanded,
      fromCollapsedHeader: !fileExpanded,
    }, sessionId)
    setApplyStartedAt(started)
    setApplying(true)
    setApplyProgress({
      stage: 'reading',
      label: applyStageLabel('reading'),
      detail: `Reading ${filename}…`,
    })
    let destinationNote = 'Saved to the session copy'
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const fileData2 = await api.sessionFiles.get(sessionId, effectiveFileId)
      verifyFileRead(fileData2, sessionId, effectiveFileId, filename)
      if (!originalCode) setOriginalCode(fileData2.content)

      setApplyProgress({
        stage: 'applying',
        label: applyStageLabel('applying'),
        detail: `Applying ${n} change${n !== 1 ? 's' : ''} to ${filename}…`,
      })
      const outcome = await applyChanges({
        filename,
        sessionId,
        fileId: effectiveFileId,
        changes: selectedChanges,
        fileContent: fileData2.content,
        expectedSha: fileData2.content_sha,
        mode: selectedChanges.length === 1 ? 'one' : 'all',
      })
      const result = outcome.raw

      const newContent = result.modified_content
      if (outcome.changed) {
        try {
          setApplyProgress({
            stage: 'saving',
            label: applyStageLabel('saving'),
            detail: `Saving updated ${filename}…`,
          })
          const changeLabel = selectedChanges.length === 1
            ? `Applied: ${selectedChanges[0]?.symbol?.full_path || selectedChanges[0]?.symbol?.name || 'change'}`
            : `Applied ${selectedChanges.length} changes`
          assertActiveFile(sessionId, effectiveFileId, filename)
          const saved = await api.sessionFiles.update(sessionId, effectiveFileId, newContent, changeLabel,
            fileData2.content_sha, outcome.appliedIds, selectedChanges.length === 1 ? selectedChanges[0] : undefined)
          destinationNote = saved?.written_to_disk ? 'Written to disk' : 'Saved to the session copy'
          console.debug('[InlineDiffCard] DB updated OK, re-syncing originalCode from DB')
          // Re-fetch originalCode from DB — replicates what page refresh does on mount.
          // This ensures the next round of edits starts from the true DB state.
          try {
            setApplyProgress({
              stage: 'syncing',
              label: applyStageLabel('syncing'),
              detail: `Refreshing ${filename} from session…`,
            })
            const freshFile = await api.sessionFiles.get(sessionId, effectiveFileId)
            if (freshFile?.content) {
              setOriginalCode(freshFile.content)
              console.debug('[InlineDiffCard] originalCode re-synced, len=', freshFile.content.length)
            }
          } catch (refetchErr: any) {
            // Non-fatal: originalCode may be stale but DB is correct.
            // Next refresh will fix it. Log for diagnosis.
            console.warn('[InlineDiffCard] originalCode re-fetch failed (non-fatal):', refetchErr?.message)
          }
          // Refresh session files list so GitHub sync status reflects new updated_at
          refreshInBackground(sessionId)
        } catch (err: any) {
          console.error('[InlineDiffCard] sessionFiles.update FAILED:', err?.message || err)
          refreshInBackground(sessionId)
          throw new Error(err?.message || 'File not saved. Refresh and review before retrying.')
        }
      }

      // ── Per-change failure surfacing (v3.4) ──────────────────────────
      // The backend now applies what it can and reports what it couldn't.
      // Never silently mark a dropped change as applied.
      const allFailedChanges: any[] = Array.isArray(result?.failed_changes) ? result.failed_changes : []
      // Split "already applied elsewhere" (structural idempotency check done
      // server-side — not a real failure, see surgical_editor.py) from
      // changes that genuinely could not be applied and still need action.
      const alreadyAppliedIds = new Set(
        allFailedChanges.filter((f: any) => f.already_applied).map((f: any) => f.change_id).filter(Boolean)
      )
      const failedChanges = allFailedChanges.filter((f: any) => !f.already_applied)
      const failedIds = new Set(failedChanges.map((f: any) => f.change_id).filter(Boolean))
      const okCount = selectedChanges.length - failedChanges.length - alreadyAppliedIds.size

      if (failedChanges.length > 0) {
        setFileError(failedChanges.map((f: any) => applyFailureCopy(f.code)).join(' '))
        console.warn('[InlineDiffCard] apply reported failed changes:', failedChanges)
        clientLog('diff_apply_partial_failures', {
          filename,
          fileId: effectiveFileId,
          failedCount: failedChanges.length,
          okCount,
          symbols: failedChanges.map((f: any) => String(f.symbol || '?')).slice(0, 8),
          elapsedMs: Date.now() - started,
        }, sessionId)
        const names = failedChanges.map((f: any) => f.symbol || '?').slice(0, 3).join(', ')
        toast.error(
          `${failedChanges.length} change${failedChanges.length !== 1 ? 's' : ''} could not be applied (${names})`,
          failedChanges.map((f: any) => applyFailureCopy(f.code)).filter((text: string, index: number, all: string[]) => all.indexOf(text) === index).join(' '),
        )
      }
      if (okCount > 0) {
        clientLog('diff_apply_succeeded', {
          filename,
          fileId: effectiveFileId,
          okCount,
          failedCount: failedChanges.length,
          elapsedMs: Date.now() - started,
        }, sessionId)
        toast.success(`${destinationNote} · ${okCount} change${okCount !== 1 ? 's' : ''} in ${filename}`)
      }
      setModifiedCode(undefined)  // clear so LivePreview falls back to originalCode (fresh from DB)
      setPreviewKey(k => k + 1)     // force full remount — replicates page refresh
      if (outcome.changed) onApplied?.(filename, newContent)
      setApplyProgress({
        stage: 'marking',
        label: applyStageLabel('marking'),
        detail: 'Recording applied status…',
      })
      const markPromises: Promise<any>[] = []
      for (const change of selectedChanges) {
        // Already-applied changes are marked done too (no error, no retry
        // prompt) — they just weren't reported as a fresh "applied_count"
        // by the backend because there was nothing new to write.
        if (!failedIds.has(change.id)) markPromises.push(Promise.resolve(markApplied(change.id, change.diff)))
      }
      // Wait for the backend DB writes to land before telling ApplyAllButton
      // (and other cards) to re-check applied state.
      await Promise.all(markPromises)
      notifyApplied()
    } catch (e: any) {
      const errMsg: string = e?.message || 'Apply failed'
      setFileError(errMsg)
      clientLog('diff_apply_failed', { filename, fileId: effectiveFileId, changeCount: selectedChanges.length,
        error: String(errMsg).slice(0, 240), elapsedMs: Date.now() - started, fileExpanded }, sessionId)
    } finally {
      setApplying(false)
      setApplyProgress(null)
      releaseApplyLock(effectiveFileId)
    }
  }

  // Undo is file-level, not per-change: the backend reverts the file's most
  // recent saved version regardless of how many changes were bundled into
  // that save. So one click clears every change's applied/skipped state for
  // this file, not just the row the click happened to be near.
  const FILE_UNDO_KEY = '__file__'
  const handleFileUndo = async () => {
    setUndoing(p => ({ ...p, [FILE_UNDO_KEY]: true }))
    setFileError('')
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const result = await api.sessionFiles.undo(sessionId, effectiveFileId)
      let revertedAdded = 0, revertedRemoved = 0
      for (const c of realChanges) {
        if (!applied[c.id]) continue
        try { localStorage.removeItem(skippedKey(sessionId, c.id)) } catch {}
        if (sessionId) api.surgical.unmarkApplied(sessionId, c.id).catch(() => {})
        if (c.diff) {
          const { added, removed } = diffLineCounts(c.diff)
          revertedAdded += added
          revertedRemoved += removed
        }
      }
      if (revertedAdded || revertedRemoved) revertDiffStats(effectiveFileId, revertedAdded, revertedRemoved)
      setApplied({})
      setSkipped({})
      setModifiedCode(undefined)
      // Sync originalCode to reverted content — replicates refresh behavior
      if (result.content) setOriginalCode(result.content)
      refreshInBackground(sessionId)
      onApplied?.(filename, result.content)
      toast.success(
        result.disk === 'written'
          ? `Reverted ${filename} in the chat and on disk`
          : result.disk === 'conflict'
            ? `Reverted ${filename} in the chat. The file on disk has other changes, so it was left alone.`
            : `Reverted ${filename} to the previous version`
      )
      notifyApplied()
      onChangeApplied?.(-1)
    } catch (e: any) {
      setFileError(e.message || 'Undo failed')
    } finally {
      setUndoing(p => ({ ...p, [FILE_UNDO_KEY]: false }))
    }
  }

  // Restore confirm countdown. State lives with the other hooks so a file
  // with no real diff can return early without changing the hook count.
  const clearArmTimers = () => {
    if (armIntervalRef.current) { clearInterval(armIntervalRef.current); armIntervalRef.current = null }
    if (armTimeoutRef.current) { clearTimeout(armTimeoutRef.current); armTimeoutRef.current = null }
  }

  const cancelArmedRestore = () => {
    clearArmTimers()
    setArmedVersionId(null)
    setArmCountdown(0)
  }

  const armRestore = (versionId: string) => {
    clearArmTimers()
    setArmedVersionId(versionId)
    setArmCountdown(3)
    armIntervalRef.current = setInterval(() => {
      setArmCountdown(c => (c > 1 ? c - 1 : 0))
    }, 1000)
    armTimeoutRef.current = setTimeout(() => {
      clearArmTimers()
      setArmedVersionId(null)
      setArmCountdown(0)
      handleRestoreVersion(versionId)
    }, 3000)
  }

  const openHistory = async () => {
    setShowHistory(true)
    setLoadingVersions(true)
    setFileError('')
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const v = await api.sessionFiles.listVersions(sessionId, effectiveFileId)
      setVersions(v)
    } catch (e: any) {
      setFileError(e.message || 'Failed to load history')
      setVersions([])
    } finally {
      setLoadingVersions(false)
    }
  }

  const handleRestoreVersion = async (versionId: string) => {
    setRestoringId(versionId)
    setFileError('')
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const result = await api.sessionFiles.restoreVersion(sessionId, effectiveFileId, versionId)
      // Restoring changes file content out from under the applied/skipped
      // bookkeeping (same reasoning as file-level undo above) — clear it.
      for (const c of realChanges) {
        try { localStorage.removeItem(skippedKey(sessionId, c.id)) } catch {}
      }
      setApplied({})
      setSkipped({})
      setModifiedCode(undefined)
      if (result.content) setOriginalCode(result.content)
      refreshInBackground(sessionId)
      onApplied?.(filename, result.content)
      toast.success(`Restored ${filename} to selected version`)
      notifyApplied()
      onChangeApplied?.()
      setShowHistory(false)
      // Refresh the list so the freshly-created "Before restore" checkpoint shows up next time
      setVersions(null)
    } catch (e: any) {
      setFileError(e.message || 'Restore failed')
    } finally {
      setRestoringId(null)
    }
  }

  const formatVersionTime = (iso: string) => {
    try {
      const d = parseServerUtc(iso)
      if (!d) return iso
      const mins = Math.round((Date.now() - d.getTime()) / 60000)
      if (mins < 24 * 60) return relativeTimeFromServer(iso)
      return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    } catch { return iso }
  }

  const handleDownload = async () => {
    setFileError('')
    try {
      assertActiveFile(sessionId, effectiveFileId, filename)
      const fileData2 = await api.sessionFiles.get(sessionId, effectiveFileId)
      verifyFileRead(fileData2, sessionId, effectiveFileId, filename)
      const changesToApply = selectedChanges.length > 0
        ? selectedChanges
        : pendingChanges
      if (changesToApply.length === 0) {
        // Nothing pending — download current file as-is
        saveBlob(new Blob([fileData2.content], { type: 'text/plain' }), filename)
        toast.success(`Downloaded ${filename}`)
        return
      }
      const outcome = await applyChanges({
        filename,
        sessionId,
        changes: changesToApply,
        fileContent: fileData2.content,
        mode: changesToApply.length === 1 ? 'one' : 'all',
      })
      const result = outcome.raw
      const content = result.modified_content || fileData2.content
      saveBlob(new Blob([content], { type: 'text/plain' }), filename)
      toast.success(`Downloaded ${filename}`)
    } catch (e: any) {
      setFileError(e.message || 'Download failed')
    }
  }

  const toggleCheck = (id: string) => setChecked(p => ({ ...p, [id]: !p[id] }))
  const toggleDiff = (id: string) => setDiffExpanded(p => ({ ...p, [id]: !p[id] }))

  const skipAll = () => {
    const ids = pendingChanges.map((c: any) => c.id)
    api.changes.setAside(sessionId, ids)
      // Kept in this browser only when the server could not be told; a later load sends it.
      .catch(() => { for (const id of ids) saveSkipped(sessionId, id) })
      .then(() => notifyApplied()) // Re-evaluate pending review and deferred folder refreshes.
    setSkipped(p => ({
      ...p,
      ...Object.fromEntries(pendingChanges.map((c: any) => [c.id, true]))
    }))
    setChecked(Object.fromEntries(pendingChanges.map((c: any) => [c.id, false])))
  }

  return (
    <div
      id={effectiveFileId ? `diff-${effectiveFileId}` : undefined}
      className={`border rounded-xl mb-2 overflow-hidden ${
      allApplied ? 'border-success/30 bg-success/5' : 'border-border'
    }`}>
      {/* ── Collapsed-by-default file row (Cursor-like) ─────────────────── */}
      <div className={`flex flex-wrap items-center gap-2 px-3 py-2 ${fileExpanded ? 'bg-surface border-b border-border/50' : 'bg-surface/80'}`}>
        <button
          type="button"
          onClick={() => {
            const next = !fileExpanded
            setFileExpanded(next)
            clientLog('diff_file_expanded_toggled', {
              filename,
              expanded: next,
              changeCount: realChanges.length,
              pendingCount: pendingChanges.length,
            }, sessionId)
          }}
          className="flex items-center gap-1.5 min-w-0 flex-wrap flex-1 basis-56 text-left rounded-md -ml-1 pl-1 py-0.5 hover:bg-overlay/40 transition-colors"
          title={fileExpanded ? 'Collapse file details' : 'Expand to review changes'}
          aria-expanded={fileExpanded}
        >
          <KeyboardArrowRight
            sx={{ fontSize: 16 }}
            className={`text-muted flex-shrink-0 transition-transform ${fileExpanded ? 'rotate-90' : ''}`}
          />
          <Description sx={{ fontSize: 14 }} className="text-accent flex-shrink-0" />
          <span className="text-[13px] font-semibold text-ink [overflow-wrap:anywhere]">{filename}</span>
          {realChanges.some((change: any) => !serverChanges[change.id] && supersededIds.includes(change.id)) && (
            <span className="text-[10px] font-medium text-warning flex-shrink-0">Superseded by a newer edit</span>
          )}
          <span className="text-[11px] text-muted/70 flex-shrink-0">
            {realChanges.length} change{realChanges.length !== 1 ? 's' : ''}
          </span>
          <span className="text-[11px] font-mono flex-shrink-0 tabular-nums">
            <span className="text-success">+{fileAddCount}</span>
            <span className="text-muted/40 mx-0.5">/</span>
            <span className="text-danger">-{fileRemoveCount}</span>
          </span>
        </button>

        {!fileExpanded && (
          <div
            className="flex items-center gap-1.5 flex-shrink-0"
            onClick={e => e.stopPropagation()}
          >
            {lowestConfChange && <ConfidenceBadge change={lowestConfChange} compact />}
            {reviewQa && <QABadge qa={reviewQa} compact />}
            {reviewRiskQa && <BlastRadius change={{ qa_result: reviewRiskQa }} />}
          </div>
        )}

        <div
          className="flex flex-wrap items-center gap-1.5 min-w-0 max-w-full relative"
          onClick={e => e.stopPropagation()}
        >
          {Object.values(applied).some(Boolean) && (
            <button
              onClick={handleFileUndo}
              disabled={!effectiveFileId || applying || undoing[FILE_UNDO_KEY]}
              className="flex items-center gap-1 px-2 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              title="Revert to the version before the most recent change"
            >
              <Replay sx={{ fontSize: 11 }} />
              {undoing[FILE_UNDO_KEY] ? 'Reverting...' : 'Undo'}
            </button>
          )}

          <button
            disabled={!effectiveFileId || applying}
            onClick={() => (showHistory ? setShowHistory(false) : openHistory())}
            className="flex items-center gap-1 px-2 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink transition-colors"
            title="Browse and restore any previous version of this file"
          >
            <History sx={{ fontSize: 12 }} />
            History
          </button>

          {showHistory && (
            <div className="absolute right-0 top-full mt-1.5 w-72 max-h-80 overflow-y-auto bg-surface border border-border rounded-lg shadow-lg z-20">
              <div className="flex items-center justify-between px-3 py-2 border-b border-border/60 sticky top-0 bg-surface">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-muted/70">Version History</span>
                <button onClick={() => setShowHistory(false)} className="text-muted hover:text-ink">
                  <Close sx={{ fontSize: 14 }} />
                </button>
              </div>
              {loadingVersions && (
                <div className="px-3 py-3 text-[11px] text-muted">Loading…</div>
              )}
              {!loadingVersions && versions && versions.length === 0 && (
                <div className="px-3 py-3 text-[11px] text-muted">No saved versions yet — this file hasn't been edited in this session.</div>
              )}
              {!loadingVersions && versions && versions.map(v => (
                <div key={v.id} className="flex items-center justify-between gap-2 px-3 py-2 border-b border-border/40 last:border-0 hover:bg-overlay">
                  <div className="min-w-0">
                    <div className="text-[11px] font-medium text-ink truncate">{v.label || 'Edit'}</div>
                    <div className="text-[10px] text-muted/70">{formatVersionTime(v.created_at)} · {v.lines} lines</div>
                  </div>
                  {armedVersionId === v.id ? (
                    <div className="flex-shrink-0 flex items-center gap-1">
                      <span className="text-[10px] font-semibold text-accent tabular-nums" title="Restoring — click Cancel to stop">
                        Restoring in {armCountdown}s…
                      </span>
                      <button
                        onClick={cancelArmedRestore}
                        className="flex items-center gap-1 px-2 py-1 bg-surface text-muted border border-border rounded-md text-[10px] font-semibold hover:bg-overlay hover:text-ink transition-colors"
                        title="Cancel restore"
                        autoFocus
                      >
                        <Cancel sx={{ fontSize: 11 }} />
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      onClick={() => armRestore(v.id)}
                      disabled={restoringId === v.id || (armedVersionId !== null && armedVersionId !== v.id)}
                      className="flex-shrink-0 flex items-center gap-1 px-2 py-1 bg-accent/10 text-accent border border-accent/30 rounded-md text-[10px] font-semibold hover:bg-accent/20 transition-colors disabled:opacity-50"
                      title="Restores after a 3-second countdown — you'll get a chance to cancel"
                    >
                      {restoringId === v.id ? 'Restoring…' : 'Restore'}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          {isVisualFile(filename) && (
            <button
              onClick={async () => {
                const opening = !showFilePreview
                if (opening) {
                  try {
                    const freshFile = await api.sessionFiles.get(sessionId, effectiveFileId)
                    if (freshFile?.content) setOriginalCode(freshFile.content)
                  } catch {}
                  // Show the file with this card's changes, not the file as it is now.
                  const ids = realChanges.map((c: any) => c.id).filter(Boolean)
                  const proposed = ids.length
                    ? await api.previewProposal.files(sessionId, ids).catch(() => null)
                    : null
                  setModifiedCode(proposed?.files.find(f => f.file_id === effectiveFileId)?.content)
                  setPreviewKey(k => k + 1)
                  setFileExpanded(true)
                  clientLog('diff_file_preview_opened', { filename, fileId: effectiveFileId }, sessionId)
                }
                setShowFilePreview(opening)
              }}
              className="flex items-center gap-1 px-2 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink transition-colors"
              title={showFilePreview ? 'Hide live preview' : 'Show live preview of this file'}
            >
              <Visibility sx={{ fontSize: 11 }} />
              {showFilePreview ? 'Hide Preview' : 'Preview'}
            </button>
          )}

          {folderFile && (folderFile.disk_state !== 'applied' || allApplied) && (
            <FolderFileStatus file={folderFile} disabled={applying} />
          )}
          {allApplied && effectiveFileId ? (
            realChanges.every((c: any) => applied[c.id]) ? (
              <span className="flex items-center gap-1.5 text-[12px] text-success font-semibold px-1">
                <CheckCircle sx={{ fontSize: 13 }} /> All applied
              </span>
            ) : (
              <span className="text-[12px] text-muted font-semibold px-1">
                {realChanges.some((c: any) => applied[c.id]) ? 'Partly applied' : 'Not applied'}
              </span>
            )
          ) : (
            <button
              ref={applyBtnRef}
              onClick={handleApplySelected}
              data-apply-btn
              disabled={!effectiveFileId || selectedChanges.length === 0 || applying}
              className="flex items-center gap-1 px-2.5 py-1 bg-success/15 text-success border border-success/30 rounded-lg text-[11px] font-semibold hover:bg-success/25 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
              title={reviewPending && selectedChanges.length === 0 ? 'Review in progress — you can apply once it finishes' : selectedChanges.length === 0 ? 'No changes selected — expand to review checkboxes' : `Apply ${selectedChanges.length} selected change${selectedChanges.length !== 1 ? 's' : ''}`}
            >
              <CheckCircle sx={{ fontSize: 12 }} />
              {applying
                ? (applyProgress?.label || 'Applying…')
                : selectedChanges.length === 0
                  ? (reviewPending ? 'Checking…' : 'Apply')
                  : `Apply ${selectedChanges.length}`}
            </button>
          )}
        </div>
      </div>

      {(!effectiveFileId || fileError) && (
        <p role="alert" className="px-3 py-2 text-xs text-danger [overflow-wrap:anywhere]">{!effectiveFileId ? identityError : fileError}</p>
      )}
      {!fileExpanded && realChanges.length > 1 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 border-t border-border/40 bg-surface/60">
          {realChanges.map((change: any) => {
            const qa = qaFor(change)
            return (
              <div key={change.id} className="flex items-center gap-1.5 min-w-0">
                <code className="text-[11px] text-accent font-mono truncate max-w-[160px]">
                  {change.symbol?.full_path || change.symbol?.name || 'unknown'}
                </code>
                {applied[change.id] ? (
                  <span className="text-[10px] font-semibold text-success">
                    {serverChanges[change.id] ? statusLabel(serverChanges[change.id].status) : 'Applied'}
                  </span>
                ) : skipped[change.id] ? (
                  <span className="text-[10px] font-semibold text-muted/70" title={serverChanges[change.id]?.reason}>
                    {serverChanges[change.id] ? statusLabel(serverChanges[change.id].status) : 'Skipped'}
                  </span>
                ) : (
                  <>
                    <ConfidenceBadge change={change} compact />
                    {qa && <QABadge qa={qa} compact />}
                  </>
                )}
              </div>
            )
          })}
        </div>
      )}

      {applying && applyProgress && (
        <div className="px-3 pb-2 border-t border-border/40 bg-surface/60">
          <ApplyProgressStrip progress={applyProgress} startedAt={applyStartedAt} />
        </div>
      )}

      {fileExpanded && (
        <>
          {isVisualFile(filename) && showFilePreview && (
            <div className="border-t border-border">
              <LivePreview
                key={previewKey}
                code={originalCode || '// Loading...'}
                filename={filename}
                modifiedCode={modifiedCode}
                sessionId={sessionId}
                fileId={effectiveFileId}
              />
            </div>
          )}

          {realChanges.map((change: any, idx: number) => {
            const shownQa = qaFor(change)
            const gate = gateFor(change)
            const acked = Boolean(llmAck[change.id])
            const res = resolved[change.id]
            const applyLocked = !res && ((gate.kind === 'ack_required' && !acked) || gate.kind === 'pending')
            const isApplied = applied[change.id]
            const isSkipped = !isApplied && skipped[change.id]
            const isChecked = checked[change.id] && !applyLocked && !isSkipped
            const isExpanded = diffExpanded[change.id]
            const evidence = provenanceEvidence(change.qa_result, 4)

            const addCount = (change.diff || '').split('\n')
              .filter((l: string) => l.startsWith('+') && !l.startsWith('+++')).length
            const removeCount = (change.diff || '').split('\n')
              .filter((l: string) => l.startsWith('-') && !l.startsWith('---')).length

            return (
              <div key={change.id} className={`border-t border-border/60`}>
                <div className={`flex items-center gap-3 px-4 py-3 ${isApplied ? 'bg-success/5' : 'bg-base/60'}`}>
                  <div className="flex-shrink-0 w-5 flex items-center justify-center">
                    {isApplied ? (
                      <CheckCircle sx={{ fontSize: 16 }} className="text-success" />
                    ) : (
                      <input
                        type="checkbox"
                        checked={isChecked}
                        disabled={applyLocked}
                        onChange={() => toggleCheck(change.id)}
                        className="w-4 h-4 cursor-pointer accent-emerald-500 disabled:opacity-40"
                        title={
                          gate.kind === 'pending'
                            ? 'Review in progress — you can apply once it finishes'
                            : gate.kind === 'hard_stop'
                            ? 'Machine-verified QA block — fix or Retry with QA'
                            : gate.kind === 'ack_required' && !acked
                              ? 'Acknowledge the LLM QA finding below to enable Apply'
                              : isChecked ? 'Uncheck to skip this change' : 'Check to include this change'
                        }
                      />
                    )}
                  </div>

                  <span className="w-5 h-5 flex items-center justify-center text-[11px] font-bold bg-accent/15 text-accent rounded-full flex-shrink-0">
                    {idx + 1}
                  </span>

                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <code className="text-[12px] text-accent font-mono truncate max-w-[180px]">
                        {change.symbol?.full_path || change.symbol?.name || 'unknown'}
                      </code>
                      {change.symbol?.start_line && (
                        <span className="text-[10px] px-1.5 py-0.5 bg-accent/10 text-accent border border-accent/20 rounded font-mono">
                          L{change.symbol.start_line}
                          {change.symbol.end_line && change.symbol.end_line !== change.symbol.start_line
                            ? `–${change.symbol.end_line}` : ''}
                        </span>
                      )}
                    </div>
                    <p className="text-[12px] text-muted mt-0.5 truncate">{change.description}</p>
                  </div>

                  <div className="flex items-center gap-1.5 flex-shrink-0 flex-wrap justify-end">
                    <span className="text-[11px] font-mono">
                      <span className="text-success">+{addCount}</span>
                      <span className="text-muted/40 mx-0.5">/</span>
                      <span className="text-danger">-{removeCount}</span>
                    </span>
                    <ConfidenceBadge change={change} />
                    {(() => {
                      const qa = shownQa
                      if (qa) return <QABadge qa={qa} />
                      if (qaStatus === 'pending') {
                        const state = qaCardState({
                          qaStatus, note: qa, progress: liveProgress[change.id], now,
                        })
                        const label = state.kind === 'fixing'
                          ? `Fixing — round ${state.round} of ${state.rounds}`
                          : state.kind === 'running'
                            ? `Checking${state.model ? ` (${state.model})` : ''} ${state.done}/${state.total || '…'} — ${state.elapsedS}s`
                            : 'Checking'
                        return <span className="text-[10px] font-medium text-muted">{label}</span>
                      }
                      if (qaStatus === 'unfinished') return <span className="text-[10px] font-medium text-warning">QA unfinished</span>
                      return null
                    })()}
                    {shownQa && <BlastRadius change={{ qa_result: shownQa }} />}
                    {typeof change.confidence === 'number' && change.confidence < 7 && shownQa?.verdict !== 'safe' && !applyLocked && (
                      <span className="flex items-center gap-1 text-[10px] text-warning">
                        <Warning sx={{ fontSize: 10 }} /> Review
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 flex-shrink-0">
                    {isSkipped && !isApplied && (
                      <span
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-muted/20 text-muted/70 text-[10px] font-semibold border border-border/50"
                        title={serverChanges[change.id]?.reason || (res ? `${res.by === 'agent' ? 'Closed by the agent' : 'Closed by you'}${res.reason ? `: ${res.reason}` : ''}` : undefined)}
                      >
                        <Cancel sx={{ fontSize: 9 }} /> {serverChanges[change.id] && !res ? statusLabel(serverChanges[change.id].status) : resolutionLabel(res)}
                      </span>
                    )}
                    {isSkipped && !isApplied && serverChanges[change.id] && canInclude(serverChanges[change.id].status) && (
                      <button
                        onClick={() => includeChange(change.id)}
                        className="px-2.5 py-1 bg-surface text-accent border border-accent/30 rounded-lg text-[11px] font-semibold hover:bg-overlay transition-colors"
                        title={serverChanges[change.id].reason}
                      >
                        {serverChanges[change.id].status === 'replaced' ? 'Use this instead'
                          : serverChanges[change.id].status === 'removed' ? 'Restore' : 'Include'}
                      </button>
                    )}
                    {!isApplied && !isSkipped && ['no_fit', 'unknown', 'no_file'].includes(serverChanges[change.id]?.status || '') && (
                      <span className="text-[10px] font-semibold text-warning" title={serverChanges[change.id].reason}>
                        {statusLabel(serverChanges[change.id].status)}
                      </span>
                    )}
                    {!isApplied && !res && !isSkipped && (gate.kind === 'hard_stop' || gate.kind === 'ack_required' || change.qa_result?.hard_blocked) && (
                      <button
                        onClick={() => dismissChange(change.id)}
                        className="flex items-center gap-1 px-2.5 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink transition-colors"
                        title="Close this flagged change without applying it"
                      >
                        <Close sx={{ fontSize: 12 }} />
                        <span>Dismiss</span>
                      </button>
                    )}
                    {!res && (gate.kind === 'hard_stop' || change.qa_result?.hard_blocked) && onRetryWithQA && (
                      <button
                        onClick={() => {
                          const siblings = realChanges
                            .filter((c: any) => c.id !== change.id)
                            .map((c: any) => ({
                              symbol: c.symbol?.full_path || c.symbol?.name || 'change',
                              state: applied[c.id] ? 'applied' : (resolved[c.id]?.state || (skipped[c.id] ? 'skipped' : 'pending')),
                            }))
                          const reportText = buildQARetryReportText(fileData.filename || filename, change, { siblings })
                          clientLog('qa_retry_with_qa_clicked', {
                            filename,
                            changeId: change.id,
                            sources: gate.sources,
                            hardStop: gate.kind === 'hard_stop',
                          }, sessionId)
                          onRetryWithQA(reportText)
                          toast.success('Sent the QA report back — asking for another fix...')
                        }}
                        className="flex items-center gap-1 px-2.5 py-1 bg-danger/10 text-danger border border-danger/40 rounded-lg text-[11px] font-semibold hover:bg-danger/20 transition-colors animate-pulse"
                        title="Send this failed QA report back to the agent for another fix — the same thing as pasting it into chat yourself"
                      >
                        <Replay sx={{ fontSize: 12 }} />
                        <span>Retry with QA</span>
                      </button>
                    )}

                    <button
                      onClick={() => toggleDiff(change.id)}
                      className="flex items-center gap-1 px-2.5 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink transition-colors"
                      title={isExpanded ? 'Collapse diff' : 'View diff'}
                    >
                      {isExpanded ? <KeyboardArrowUp sx={{ fontSize: 12 }} /> : <KeyboardArrowDown sx={{ fontSize: 12 }} />}
                      <span>Diff</span>
                    </button>
                  </div>
                </div>

                {/* Provenance + Option A apply policy (must not hide Diff/Retry/History) */}
                {!isApplied && !res && proofs[change.id]?.proven && (
                  <div className="px-4 py-2 border-t border-border/40 text-[11px] bg-success/5 text-ink flex items-center gap-2">
                    <span className="flex-1">This change is already in your file. {proofs[change.id].reason}</span>
                    <button
                      onClick={() => {
                        api.surgical.resolveByProof(sessionId, change.id)
                          .then(() => { clientLog('client_change_closed_by_proof', { filename, changeId: change.id }, sessionId); notifyApplied() })
                          .catch(() => toast.error('Could not close this change.'))
                      }}
                      className="px-2.5 py-1 bg-surface text-muted border border-border rounded-lg text-[11px] font-semibold hover:bg-overlay hover:text-ink"
                    >
                      Close it
                    </button>
                  </div>
                )}

                {!isApplied && !res && !proofs[change.id]?.proven && gate.kind !== 'allowed' && !(shownQa?.verdict === 'safe') && (
                  <div className={`px-4 py-2 border-t border-border/40 text-[11px] ${
                    gate.kind === 'hard_stop'
                      ? 'bg-danger/5 text-danger'
                      : 'bg-warning/5 text-warning'
                  }`}>
                    <div className="font-semibold mb-1">
                      {gate.kind === 'hard_stop'
                        ? 'Machine-verified failure'
                        : 'Blocked — LLM QA only'}
                      <span className="font-normal opacity-80"> · {gate.reasons.join(' · ')}</span>
                    </div>
                    {evidence.length > 0 && (
                      <ul className="space-y-0.5 mb-1.5 text-muted">
                        {evidence.map((line, i) => (
                          <li key={i} className="font-mono text-[10px] truncate" title={line}>• {line}</li>
                        ))}
                      </ul>
                    )}
                    {gate.kind === 'hard_stop' ? (
                      <p className="text-muted">
                        Apply stays available. The red note is the compile or structural finding.
                      </p>
                    ) : (
                      <label className="flex items-start gap-2 cursor-pointer text-ink">
                        <input
                          type="checkbox"
                          className="mt-0.5 accent-amber-500"
                          checked={acked}
                          onChange={(e) => {
                            const next = e.target.checked
                            setLlmAck(p => ({ ...p, [change.id]: next }))
                            if (next) {
                              setChecked(p => ({ ...p, [change.id]: true }))
                              clientLog('qa_llm_ack_confirmed', {
                                filename,
                                changeId: change.id,
                                sources: gate.sources,
                                score: change.qa_result?.qa_score ?? null,
                              }, sessionId)
                            } else {
                              setChecked(p => ({ ...p, [change.id]: false }))
                              clientLog('qa_llm_ack_revoked', {
                                filename,
                                changeId: change.id,
                              }, sessionId)
                            }
                          }}
                        />
                        <span>
                          I reviewed this LLM QA finding — allow Apply for this change.
                          <span className="block text-muted mt-0.5">
                            Sticky Apply All still skips blocked rows; use this card’s Apply after acknowledging.
                          </span>
                        </span>
                      </label>
                    )}
                  </div>
                )}

                {isExpanded && (
                  <div className="border-t border-border">
                    <div className="flex items-center gap-2 px-4 py-1.5 bg-base border-b border-border/60">
                      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted/70">Diff Preview</span>
                      {(() => {
                        const startLine = parseDiffStartLine(change.diff || '')
                        return startLine ? (
                          <span className="text-[10px] text-accent/70 font-mono">@ line {startLine}</span>
                        ) : null
                      })()}
                      <span className="text-[10px] text-faint ml-auto">
                        <span className="text-success">+{addCount}</span>
                        {' · '}
                        <span className="text-danger">-{removeCount}</span>
                      </span>
                    </div>
                    <div className="bg-base max-h-96 overflow-y-auto">
                      <DiffBlock diff={change.diff || ''} language={langFromFilename} />
                    </div>
                  </div>
                )}
              </div>
            )
          })}

          <div className="flex flex-col gap-2 px-4 py-3 bg-surface/60 border-t border-border">
            <div className="flex items-center gap-2">
            <button
              onClick={handleDownload}
              disabled={applying}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-surface text-muted border border-border rounded-lg text-[12px] font-semibold hover:bg-overlay transition-colors disabled:opacity-40"
              title="Download file with changes applied"
            >
              <FileDownload sx={{ fontSize: 12 }} /> Download
            </button>

            {!allApplied && (
              <div className="ml-auto flex items-center gap-2">
                {selectedChanges.length > 0 && (
                  <button
                    onClick={skipAll}
                    disabled={applying}
                    className="flex items-center gap-1.5 px-3 py-1.5 bg-surface text-muted border border-border rounded-lg text-[12px] font-semibold hover:bg-overlay transition-colors disabled:opacity-40"
                    title="Leave these changes out. You can bring them back with Restore."
                  >
                    <Cancel sx={{ fontSize: 12 }} /> Remove all
                  </button>
                )}

                <button
                  onClick={handleApplySelected}
                  disabled={!effectiveFileId || selectedChanges.length === 0 || applying}
                  className="flex items-center gap-1.5 px-4 py-1.5 bg-success/15 text-success border border-success/30 rounded-lg text-[12px] font-semibold hover:bg-success/25 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                  title={reviewPending && selectedChanges.length === 0 ? 'Review in progress — you can apply once it finishes' : selectedChanges.length === 0 ? 'No changes selected — check at least one above' : `Apply ${selectedChanges.length} selected change${selectedChanges.length !== 1 ? 's' : ''}`}
                >
                  <CheckCircle sx={{ fontSize: 12 }} />
                  {applying
                    ? (applyProgress?.label || 'Applying...')
                    : selectedChanges.length === 0
                      ? (reviewPending ? 'Checking…' : 'Nothing selected')
                      : `Apply Selected (${selectedChanges.length})`
                  }
                </button>
              </div>
            )}
            </div>
          </div>
        </>
      )}
    </div>
  )
}

export function InlineDiffCard({ result, sessionId, onApplied, onRetryWithQA, supersededIds = [] }: Props) {
  const [showTestRunner, setShowTestRunner] = useState(false)
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [risksOpen, setRisksOpen] = useState(false)
  const [appliedCount, setAppliedCount] = useState(0)
  const fileEntries = Object.entries(result.changes_by_file || {})
  const totalChanges = fileEntries.reduce((sum, [, v]) => sum + (v.changes?.length || 0), 0)
  const fileCount = fileEntries.length
  const liveNotes = useAppStore(s => s.qaNotes[sessionId] ?? EMPTY_QA_NOTES)
  const changeIds = fileEntries.flatMap(([, file]) => (file.changes || []).map((c: any) => c.id).filter(Boolean))
  const checkSettled = (result as any).qa_status === 'pending'
    && changeIds.length > 0
    && changeIds.every((id: string) => liveNotes[id])
  const scored = fileEntries.length > 0 && fileEntries.every(([, file]) =>
    (file.changes || []).every((c: any) => c?.qa_result?.verdict),
  )
  const summary = (checkSettled || (scored && /still running/i.test(result.summary || '')))
    ? 'Ready to apply.'
    : (result.summary || '')
  const failedSteps = result.failed_steps || []
  const retried = useAppStore(s => coveredLater(s.messages, result))
  const lintNotes = result.lint_notes || []
  if (result.plan_review || (fileCount === 0 && totalChanges === 0 && failedSteps.length > 0)) {
    const retryStep = (step: { filename: string; symbol: string; reason: string }) => {
      onRetryWithQA?.(
        `Retry this step: ${step.symbol || 'the edit'} in ${step.filename || 'the file'}. ${step.reason}`,
      )
    }
    return (
      <div className="mt-2 rounded-xl border border-border bg-surface/40">
        <div className="px-3 py-2.5 border-b border-border/60">
          <div className="text-[13px] font-semibold text-ink">
            {summary || 'Review'}
          </div>
          {lintNotes.length > 0 && (
            <ul className="mt-2 space-y-1">
              {lintNotes.map((note, i) => (
                <li key={i} className="text-[12px] text-warning">{note}</li>
              ))}
            </ul>
          )}
        </div>
        {failedSteps.length > 0 && (
          <ul className="divide-y divide-border/40">
            {failedSteps.map((step, i) => (
              <li key={i} className="px-3 py-2 flex items-start gap-2">
                <div className="min-w-0 flex-1">
                  <div className="text-[12px] font-medium text-ink">
                    {step.symbol || 'Step'} in {step.filename || 'a file'}
                  </div>
                  <p className="text-[12px] text-muted mt-0.5">{step.reason}</p>
                </div>
                {onRetryWithQA && (
                  <button
                    type="button"
                    onClick={() => retryStep(step)}
                    className="shrink-0 text-[11px] font-semibold px-2 py-1 rounded-lg text-accent border border-accent/30"
                  >
                    Retry this step
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {fileEntries.map(([filename, fileData]) => (
          <FileChangeCard
            key={`${sessionId}:${filename}:${fileData.file_id || ""}`}
            filename={filename}
            fileData={fileData}
            sessionId={sessionId}
            supersededIds={supersededIds}
            qaStatus={(result as any).qa_status || ''}
            onApplied={onApplied}
            onChangeApplied={() => { setShowTestRunner(true) }}
          />
        ))}
        {result.plan_review && failedSteps.length > 0 && onRetryWithQA && (
          <div className="px-3 py-2 border-t border-border/60">
            <button
              type="button"
              onClick={() => onRetryWithQA('Retry the remaining plan steps.')}
              className="text-[12px] font-semibold px-3 py-1.5 rounded-lg bg-accent/15 text-accent border border-accent/30"
            >
              Retry remaining
            </button>
          </div>
        )}
      </div>
    )
  }

  const allApplied = appliedCount >= totalChanges

  return (
    <div className="mt-2">
      {/* Dense one-line result strip — reasoning is opt-in; risks have their own toggle */}
      <div className="flex items-center gap-2 mb-2 min-w-0">
        <span className="text-[13px] font-semibold text-ink truncate min-w-0">
          {summary || `${totalChanges} change${totalChanges !== 1 ? 's' : ''} ready`}
        </span>
        <span className="text-[11px] text-muted/70 flex-shrink-0 tabular-nums">
          {fileCount} file{fileCount !== 1 ? 's' : ''} · {totalChanges} change{totalChanges !== 1 ? 's' : ''}
        </span>
        {(result as any).qa_autofix_rounds === 0 && fileEntries.some(([, f]) => (f.changes || []).some((c: any) => c?.qa_result?.verdict === 'blocked')) && (
          <span className="text-[11px] text-warning flex-shrink-0" title="QA auto-fix rounds are set to 0, so a blocked change is not repaired automatically">
            Auto-fix is off in Settings
          </span>
        )}
        {totalChanges > 0 && !allApplied && (
          <span className="flex-shrink-0">
            <PreviewChangesButton sessionId={sessionId} only={cardTargets(result)} />
          </span>
        )}
        {result.reasoning && (
          <button
            type="button"
            onClick={() => {
              const next = !detailsOpen
              setDetailsOpen(next)
              clientLog('diff_result_details_toggled', {
                open: next,
                fileCount,
                totalChanges,
              }, sessionId)
            }}
            className="ml-auto flex-shrink-0 text-[11px] text-muted hover:text-ink font-semibold px-1.5 py-0.5 rounded border border-border/60 hover:bg-overlay transition-colors"
          >
            {detailsOpen ? 'Hide details' : 'Details'}
          </button>
        )}
      </div>

      {detailsOpen && result.reasoning && (
        <p className="text-[12px] text-muted/70 mb-2 italic">{result.reasoning}</p>
      )}

      {/* Per-file cards — each collapsed by default */}
      {fileEntries.map(([filename, fileData]) => (
        <FileChangeCard
          key={`${sessionId}:${filename}:${fileData.file_id || ""}`}
          filename={filename}
          fileData={fileData}
          sessionId={sessionId}
          supersededIds={supersededIds}
          qaStatus={(result as any).qa_status || ''}
          onApplied={onApplied}
          onChangeApplied={(delta = 1) => { setAppliedCount(n => Math.max(0, n + delta)); setShowTestRunner(true) }}
          onRetryWithQA={onRetryWithQA}
        />
      ))}

      {/* Edits that were dropped after the agent said they were ready. Without this
          the card looks complete and the user waits on an edit that does not exist. */}
      {failedSteps.length > 0 && !retried && (
        <div className="mt-2 px-3 py-2 bg-danger/10 border border-danger/30 rounded-lg" role="alert">
          <div className="text-[12px] font-semibold text-danger">
            {failedSteps.length === 1 ? '1 edit was not applied' : `${failedSteps.length} edits were not applied`}
          </div>
          <ul className="mt-1 space-y-1">
            {failedSteps.map((step, i) => (
              <li key={i} className="text-[12px] text-ink/80">{step.reason}</li>
            ))}
          </ul>
          {onRetryWithQA && (
            <button
              type="button"
              onClick={() => onRetryWithQA(retryFailedStepsMessage(failedSteps))}
              className="mt-2 text-[11px] font-semibold px-2 py-1 rounded-lg text-accent border border-accent/30"
            >
              Retry
            </button>
          )}
        </div>
      )}

      {/* Skipped changes notice */}
      {result.skipped_changes && result.skipped_changes.length > 0 && (
        <>
          {/* already_matches — quiet grey, genuinely already done */}
          {result.skipped_changes.filter((s: any) => s.reason === 'already_matches').length > 0 && (
            <div className="mt-2 flex items-start gap-2 px-3 py-2 bg-surface/60 border border-border/50 rounded-lg">
              <SkipNext sx={{ fontSize: 13 }} className="text-muted/60 mt-0.5 flex-shrink-0" />
              <div className="text-[12px] text-muted/80">
                <strong className="text-ink/60">Skipped {result.skipped_changes.filter((s: any) => s.reason === 'already_matches').length} symbol{result.skipped_changes.filter((s: any) => s.reason === 'already_matches').length !== 1 ? 's' : ''}:</strong>{' '}
                {result.skipped_changes.filter((s: any) => s.reason === 'already_matches').map((s: any, i: number, arr: any[]) => (
                  <span key={i}>
                    <code className="text-[11px] text-accent/70">{s.symbol}</code>
                    {' — code already matches'}
                    {i < arr.length - 1 ? '; ' : ''}
                  </span>
                ))}
              </div>
            </div>
          )}
          {/* no_visible_diff — yellow warning, needs manual review */}
          {result.skipped_changes.filter((s: any) => s.reason === 'no_visible_diff').length > 0 && (
            <div className="mt-2 flex items-start gap-2 px-3 py-2 bg-warning/10 border border-warning/40 rounded-lg">
              <Warning sx={{ fontSize: 13 }} className="text-warning mt-0.5 flex-shrink-0" />
              <div className="text-[12px] text-warning">
                <strong>⚠️ Unverified {result.skipped_changes.filter((s: any) => s.reason === 'no_visible_diff').length} symbol{result.skipped_changes.filter((s: any) => s.reason === 'no_visible_diff').length !== 1 ? 's' : ''}:</strong>{' '}
                {result.skipped_changes.filter((s: any) => s.reason === 'no_visible_diff').map((s: any, i: number, arr: any[]) => (
                  <span key={i}>
                    <code className="text-[11px] text-warning/80">{s.symbol}</code>
                    {' — Surgeon produced no diff. The AI may have matched a nearby pattern instead of verifying this exact function. Please inspect it manually.'}
                    {i < arr.length - 1 ? '; ' : ''}
                  </span>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* Test runner — shown after apply */}
      {showTestRunner && (
        <TestRunnerPanel inline={true} onClose={() => setShowTestRunner(false)} />
      )}

      {/* Risks alert — hidden (not removed) once all changes applied */}
      {result.risks && result.risks.length > 0 && (() => {
        // Merge risk_verdicts from all changes in this file
        const allVerdicts: Record<string, { status: string; reason: string }> = {}
        Object.values(result.changes_by_file || {}).forEach((fd: any) => {
          (fd.changes || []).forEach((ch: any) => {
            (ch.qa_result?.risk_verdicts || []).forEach((rv: any) => {
              allVerdicts[rv.risk] = { status: rv.status, reason: rv.reason }
            })
          })
        })
        const hasVerdicts = Object.keys(allVerdicts).length > 0
        const resolvedCount = hasVerdicts
          ? result.risks.filter((r: string) => allVerdicts[r]?.status === 'verified_safe').length
          : 0
        const allResolved = hasVerdicts && resolvedCount === result.risks.length
        const statusIcon: Record<string, string> = {
          verified_safe: '✅',
          warning: '⚠️',
          blocked: '🚫',
        }
        const statusColor: Record<string, string> = {
          verified_safe: 'text-success',
          warning: 'text-warning',
          blocked: 'text-danger',
        }
        return (
          <div className={`mt-2 px-3 py-2 bg-warning/10 border border-warning/25 rounded-lg transition-opacity duration-300 ${allApplied ? 'hidden' : ''}`}>
            <button
              type="button"
              onClick={() => {
                const next = !risksOpen
                setRisksOpen(next)
                clientLog('diff_risks_toggled', {
                  open: next,
                  riskCount: result.risks.length,
                }, sessionId)
              }}
              className="w-full flex items-center gap-2 text-left"
            >
              <Warning sx={{ fontSize: 13 }} className="text-warning flex-shrink-0" />
              <span className="text-[12px] font-semibold text-warning flex-1">
                {hasVerdicts
                  ? allResolved
                    ? `✅ All ${result.risks.length} risks reviewed — safe to apply`
                    : `Risks: ${resolvedCount}/${result.risks.length} verified safe`
                  : `${result.risks.length} risk${result.risks.length !== 1 ? 's' : ''}`}
              </span>
              <span className={`text-[10px] text-warning/80 transition-transform inline-flex ${risksOpen ? 'rotate-90' : ''}`}>
                <KeyboardArrowRight sx={{ fontSize: 14 }} />
              </span>
            </button>
            {risksOpen && (
            <ul className="space-y-1.5 list-none mt-1.5">
              {result.risks.map((r: string, i: number) => {
                const verdict = allVerdicts[r]
                return (
                  <li key={i} className="text-[11.5px]">
                    {verdict ? (
                      <div className="flex flex-col gap-0.5">
                        <div className={`flex items-start gap-1.5 font-medium ${statusColor[verdict.status] || 'text-warning'}`}>
                          <span className="flex-shrink-0">{statusIcon[verdict.status] || '•'}</span>
                          <span className={verdict.status === 'verified_safe' ? 'line-through opacity-80' : ''}>{r}</span>
                        </div>
                        <div className="ml-5 text-[11px] text-muted italic">{verdict.reason}</div>
                      </div>
                    ) : (
                      <div className="flex items-start gap-1.5 text-warning">
                        <span className="mt-0.5 text-warning/70">•</span>
                        <span>{r}</span>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
            )}
          </div>
        )
      })()}
    </div>
  )
}
