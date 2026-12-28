import { isClosed, statusLabel } from '../lib/changeSet'
import { loadChangeSet, useChangeSetStore } from '../stores/changeSetStore'
import { refreshFiles } from '../lib/folderFiles'
import React, { useState, useRef, useCallback } from 'react'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { vscDarkPlus, oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism'
import { useThemeStore } from '../stores/themeStore'
import { useAppStore } from '../stores/appStore'
import { api } from '../api/client'
import { toast } from '../lib/toast'
import { saveBlob } from '../lib/saveBlob'
import type { SmartResult, NewFile } from '../types'
import { InlineDiffCard } from './InlineDiffCard'
import { NewFileNotice } from './NewFileNotice'
import { LivePreview, isVisualFile } from './LivePreview'
import { Add, Check, ContentCopy, Description, FileDownload, KeyboardArrowDown, KeyboardArrowUp, Visibility } from '@mui/icons-material';

const LANG_LABELS: Record<string, string> = {
  typescript: 'TypeScript', tsx: 'TSX', javascript: 'JavaScript',
  jsx: 'JSX', python: 'Python', go: 'Go', rust: 'Rust',
  css: 'CSS', html: 'HTML', json: 'JSON', yaml: 'YAML',
  bash: 'Shell', sql: 'SQL', markdown: 'Markdown',
}

const LANG_COLORS: Record<string, string> = {
  typescript: 'text-cyan-400 bg-cyan-400/10 border-cyan-400/20',
  tsx:        'text-cyan-300 bg-cyan-300/10 border-cyan-300/20',
  javascript: 'text-yellow-400 bg-yellow-400/10 border-yellow-400/20',
  jsx:        'text-yellow-300 bg-yellow-300/10 border-yellow-300/20',
  python:     'text-blue-400 bg-blue-400/10 border-blue-400/20',
  go:         'text-teal-400 bg-teal-400/10 border-teal-400/20',
  rust:       'text-orange-400 bg-orange-400/10 border-orange-400/20',
}

function detectLang(filename: string, lang: string): string {
  if (lang && lang !== 'text') return lang.toLowerCase()
  const ext = filename.split('.').pop()?.toLowerCase() || ''
  const map: Record<string, string> = {
    ts: 'typescript', tsx: 'tsx', js: 'javascript', jsx: 'jsx',
    py: 'python', go: 'go', rs: 'rust', css: 'css', html: 'html',
    json: 'json', yaml: 'yaml', yml: 'yaml', sh: 'bash', sql: 'sql', md: 'markdown',
  }
  return map[ext] || 'text'
}

interface SingleFileCardProps {
  file: NewFile
  sessionId: string
  messageId?: string
}

function SingleFileCard({ file, sessionId, messageId }: SingleFileCardProps) {
  // An older or removed version must not be addable as if it were current.
  const proposal = useChangeSetStore(s => s.bySession[sessionId]?.changes.find(
    c => c.kind === 'new' && c.message_id === messageId && c.file === file.filename))
  const closed = !!proposal && isClosed(proposal.status)
  const include = () => {
    if (!proposal) return
    api.changes.include(sessionId, [proposal.id])
      .then(() => loadChangeSet(sessionId))
      .catch(() => setSaveError('Could not include this file. Try again.'))
  }
  const theme = useThemeStore(s => s.theme)
  // Collapsed by default for every file — keeps long files from blowing up scroll height
  const [collapsed, setCollapsed] = useState(true)
  const cardRef = useRef<HTMLDivElement>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const sessionFiles = useAppStore(s => s.sessionFiles)
  const [copied, setCopied] = useState(false)
  const [showPreview, setShowPreview] = useState(false)
  const canPreview = isVisualFile(file.filename)
  // Once saved, derive fileId from sessionFiles so LivePreview gets full bundle resolution
  const sessionFile = sessionFiles.find(sf => sf.session_id === sessionId && sf.filename === file.filename)
  const fileId = sessionFile?.id

  const lang = detectLang(file.filename, file.language)
  const label = LANG_LABELS[lang] || lang.toUpperCase() || 'CODE'
  const colorClass = LANG_COLORS[lang] || 'text-muted bg-muted/10 border-muted/20'
  const lines = file.content.split('\n')
  const PREVIEW = 12
  const isLong = lines.length > PREVIEW
  const displayCode = collapsed ? lines.slice(0, PREVIEW).join('\n') : file.content

  const handleSave = async () => {
    if (sessionFile || saving || useAppStore.getState().activeSessions !== sessionId) return
    setSaveError('')
    setSaving(true)
    try {
      await api.sessionFiles.upload(sessionId, {
        filename: file.filename,
        content: file.content,
        language: lang,
        origin: 'created',
      })
      await refreshFiles(sessionId)
      if (useAppStore.getState().activeSessions !== sessionId) return
      // Open Files panel so user can see the file immediately
      useAppStore.getState().setSidebarTab('files')
      useAppStore.getState().setSidebarPanelOpen(true)
      toast.success(`${file.filename} added to session`)
    } catch (e: any) {
      setSaveError(e?.message || 'Could not verify this file. Check Files before retrying.')
    } finally {
      setSaving(false)
    }
  }

  const handleDownload = () => {
    const name = file.filename.split('/').pop() || file.filename
    saveBlob(new Blob([file.content], { type: 'text/plain' }), name)
  }

  const handleCopy = () => {
    navigator.clipboard.writeText(file.content)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const actionClass = 'inline-flex shrink-0 items-center gap-1 whitespace-nowrap px-2 py-1 rounded-md text-[11px] transition-colors'

  return (
    <div ref={cardRef} className="new-file-card min-w-0 rounded-xl overflow-hidden border border-border/60 bg-base shadow-sm">

      {/* Header. The card often sits in a narrow pane. Identity and actions
          stack instead of painting on top of each other. */}
      <div className="new-file-card-head bg-surface/80 border-b border-border/60">
        <div className="flex items-center gap-2 min-w-0 overflow-hidden">
          <div className="flex gap-1.5 shrink-0" aria-hidden="true">
            <span className="w-3 h-3 rounded-full bg-red-500/60" />
            <span className="w-3 h-3 rounded-full bg-yellow-500/60" />
            <span className="w-3 h-3 rounded-full bg-green-500/60" />
          </div>
          <Description sx={{ fontSize: 13 }} className="text-muted shrink-0" />
          <span className="text-[12px] font-mono text-ink [overflow-wrap:anywhere] min-w-0" title={file.filename}>{file.filename}</span>
          <span className={`shrink-0 text-[10px] font-semibold px-1.5 py-0.5 rounded border ${colorClass}`}>
            {label}
          </span>
          <span className="text-[11px] text-muted shrink-0 whitespace-nowrap">{lines.length} lines</span>
        </div>

        <div className="flex flex-wrap items-center gap-0.5 max-w-full">
          <button
            type="button"
            onClick={handleCopy}
            className={`${actionClass} text-muted hover:text-ink hover:bg-overlay/60`}
          >
            {copied ? <><Check sx={{ fontSize: 12 }} className="text-success" /><span className="text-success">Copied</span></> : <><ContentCopy sx={{ fontSize: 12 }} /><span>Copy</span></>}
          </button>
          <button
            type="button"
            onClick={handleDownload}
            className={`${actionClass} text-muted hover:text-ink hover:bg-overlay/60`}
          >
            <FileDownload sx={{ fontSize: 12 }} /><span>Download</span>
          </button>
          {canPreview && (
            <button
              type="button"
              onClick={() => setShowPreview(p => !p)}
              className={`${actionClass} ${
                showPreview
                  ? 'text-accent bg-accent/10 hover:bg-accent/20'
                  : 'text-muted hover:text-ink hover:bg-overlay/60'
              }`}
            >
              <Visibility sx={{ fontSize: 12 }} /><span>{showPreview ? 'Hide' : 'Preview'}</span>
            </button>
          )}
          {isLong && (
            <button
              type="button"
              onClick={() => setCollapsed(c => !c)}
              className={`${actionClass} text-muted hover:text-ink hover:bg-overlay/60`}
            >
              {collapsed ? <KeyboardArrowDown sx={{ fontSize: 12 }} /> : <KeyboardArrowUp sx={{ fontSize: 12 }} />}
              <span>{collapsed ? 'Expand' : 'Collapse'}</span>
            </button>
          )}
        </div>
      </div>

      {/* Live Preview — same component used by InlineDiffCard's FileChangeCard for edited files */}
      {canPreview && showPreview && (
        <div className="border-b border-border/60">
          <LivePreview
            code={file.content}
            filename={file.filename}
            sessionId={sessionId}
            fileId={fileId}
          />
        </div>
      )}

      <NewFileNotice qa={file.qa_result} className="px-4 py-2" />

      {/* File summary */}
      {file.summary && (
        <div className="px-4 py-2 bg-surface/40 border-b border-border/40 text-[12px] text-muted">
          {file.summary}
        </div>
      )}

      {/* Code */}
      <div
        className="relative min-w-0 overflow-x-auto"
        // When expanded, cap the height and scroll internally (ChatGPT/Claude-style)
        // so even a 1,000-line file never dominates the page. Collapsed view only
        // shows PREVIEW lines, so no cap is needed there.
        style={!collapsed && isLong ? { maxHeight: '60vh', overflowY: 'auto' } : undefined}
      >
        <SyntaxHighlighter
          language={lang}
          style={theme === 'dark' ? vscDarkPlus : oneLight}
          showLineNumbers
          wrapLines
          lineNumberStyle={{ minWidth: '2.5em', paddingRight: '1em', color: 'rgb(var(--c-faint))', fontSize: '11px', userSelect: 'none' }}
          customStyle={{ margin: 0, padding: '1rem', background: 'transparent', fontSize: '13px', lineHeight: '1.6', fontFamily: '"JetBrains Mono","Fira Code","Cascadia Code",Menlo,monospace' }}
        >
          {displayCode}
        </SyntaxHighlighter>

        {collapsed && isLong && (
          <div className="absolute bottom-0 left-0 right-0 h-14 bg-gradient-to-t from-base to-transparent pointer-events-none" />
        )}
      </div>

      {/* Footer expand/collapse — symmetric control so long files can be collapsed
          from the bottom without scrolling back up to the header (GitHub-style) */}
      {isLong && (
        <button
          onClick={() => {
            if (collapsed) {
              setCollapsed(false)
            } else {
              setCollapsed(true)
              // Bring the card header back into view so collapsing from the bottom
              // never strands the user in empty space.
              requestAnimationFrame(() => cardRef.current?.scrollIntoView({ block: 'nearest' }))
            }
          }}
          className="w-full py-2 text-[12px] text-muted hover:text-ink hover:bg-surface/60 transition-colors border-t border-border/60 flex items-center justify-center gap-1.5"
        >
          {collapsed ? (
            <><KeyboardArrowDown sx={{ fontSize: 13 }} /> Show {lines.length - PREVIEW} more lines</>
          ) : (
            <><KeyboardArrowUp sx={{ fontSize: 13 }} /> Collapse</>
          )}
        </button>
      )}

      {saveError && <p role="alert" className="px-4 py-2 text-xs text-danger [overflow-wrap:anywhere]">{saveError}</p>}
      {/* Action bar */}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2.5 bg-surface/60 border-t border-border/60">
        <span className="text-[11px] text-muted min-w-0">
          {closed ? `${statusLabel(proposal!.status)}: ${proposal!.reason}`
            : sessionFile ? 'This path is already in the chat. Check Files for its current version.' : 'Add to session to edit with AI'}
        </span>
        {closed && !sessionFile ? (
          <button type="button" onClick={include}
            className="shrink-0 px-3 py-1.5 rounded-lg text-[12px] font-semibold text-accent border border-accent/30">
            {proposal!.status === 'replaced' ? 'Use this instead' : 'Include'}
          </button>
        ) : (
        <button
          onClick={handleSave}
          disabled={!!sessionFile || saving}
          className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap px-3 py-1.5 rounded-lg text-[12px] font-semibold transition-all ${
            sessionFile
              ? 'bg-overlay text-muted border border-border cursor-default'
              : saving
              ? 'bg-accent/20 text-accent border border-accent/40 cursor-wait'
              : 'bg-accent text-base hover:bg-accent/90 active:scale-95'
          }`}
        >
          {sessionFile ? (
            'In chat'
          ) : saving ? (
            <>Saving...</>
          ) : (
            <><Add sx={{ fontSize: 13 }} /> Add to session</>
          )}
        </button>
        )}
      </div>
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────────

interface NewFileCardProps {
  result: SmartResult
  sessionId: string
  messageId?: string
  onRetryWithQA?: (reportText: string) => void
  supersededIds?: string[]
}

export function NewFileCard({ result, sessionId, messageId, onRetryWithQA, supersededIds }: NewFileCardProps) {
  const newFiles = result.new_files || []
  const editFiles = result.changes_by_file ? Object.entries(result.changes_by_file) : []
  // Only a `create` result leaves the edits to this card. For any other result
  // the chat already draws them above it.
  const hasEdits = result.intent === 'create' && editFiles.length > 0

  // A Build can withhold every new file and keep the edits.
  if (!newFiles.length && !hasEdits) return null

  return (
    <div className="flex flex-col gap-4">
      {newFiles.length > 0 && (
        <>
          {/* Header */}
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-[11px] font-semibold text-muted/80 uppercase tracking-wider">
                {newFiles.length === 1 ? 'New file' : `${newFiles.length} new files`}
              </span>
              {((result as any).qa_status === 'pending') && (
                <span className="text-[10px] px-2 py-0.5 rounded-full border border-border text-muted">Checking</span>
              )}
              {((result as any).qa_status === 'unfinished') && (
                <span className="text-[10px] px-2 py-0.5 rounded-full border border-warning/40 text-warning">QA unfinished</span>
              )}
            </div>
            {result.summary && (
              <span className="text-[12px] text-muted truncate max-w-xs">{result.summary}</span>
            )}
          </div>

          {/* File cards */}
          {newFiles.map(file => (
            <SingleFileCard
              key={`${sessionId}:${file.filename}`}
              file={file}
              sessionId={sessionId}
              messageId={messageId}
            />
          ))}

          {/* Risks */}
          {result.risks && result.risks.length > 0 && (
            <div className="rounded-lg border border-warning/30 bg-warning/10 px-4 py-2.5">
              <p className="text-[11px] font-semibold text-warning mb-1">Things to review</p>
              {result.risks.map((r, i) => (
                <p key={i} className="text-[12px] text-warning/80">• {r}</p>
              ))}
            </div>
          )}
        </>
      )}

      {/* Mixed create+edit: show edit diffs below the new file cards */}
      {hasEdits && (
        <div className="flex flex-col gap-2">
          <span className="text-[11px] font-semibold text-muted/80 uppercase tracking-wider">
            Existing file edits
          </span>
          <InlineDiffCard result={result} sessionId={sessionId} onRetryWithQA={onRetryWithQA} supersededIds={supersededIds} />
        </div>
      )}
    </div>
  )
}
