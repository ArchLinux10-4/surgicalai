import React, { useEffect, useRef, useState } from 'react'
import { api } from '../../api/client'
import {
  CONTEXT_USAGE_DEBOUNCE_MS,
  formatPercent,
  formatTokens,
  type ContextUsageReport,
} from '../../lib/contextUsage'
import { appendPickedElementsContext } from '../../lib/pickedElementsContext'
import { serializePastedBlocks, type PastedBlock } from '../../lib/pastedBlocks'
import type { BrowserShot, PickedElementRef } from '../../stores/appStore'

type ChatMode = 'edit' | 'ask' | 'plan' | 'agent'

interface Props {
  sessionId: string
  draftText: string
  pastedBlocks: PastedBlock[]
  pickedElements: PickedElementRef[]
  browserShots: BrowserShot[]
  mode: ChatMode
  model: string
  configuredBudget?: number
  enableWebResearch: boolean
  filesCount: number
  refreshKey: number
  offline: boolean
}

export function ContextUsageMeter({
  sessionId,
  draftText,
  pastedBlocks,
  pickedElements,
  browserShots,
  mode,
  model,
  configuredBudget,
  enableWebResearch,
  filesCount,
  refreshKey,
  offline,
}: Props) {
  const [open, setOpen] = useState(false)
  const [report, setReport] = useState<ContextUsageReport | null>(null)
  const [err, setErr] = useState('')
  const abortRef = useRef<AbortController | null>(null)
  const timerRef = useRef<number | null>(null)
  const reqGen = useRef(0)

  useEffect(() => {
    if (!sessionId || offline) {
      setReport(null)
      setErr('')
      return
    }

    const composed = serializePastedBlocks(
      appendPickedElementsContext(draftText, pickedElements, browserShots),
      pastedBlocks,
    )

    if (timerRef.current != null) window.clearTimeout(timerRef.current)
    timerRef.current = window.setTimeout(() => {
      abortRef.current?.abort()
      const ac = new AbortController()
      abortRef.current = ac
      const gen = ++reqGen.current
      void api.chat
        .contextUsage({
          session_id: sessionId,
          message: composed,
          mode,
          enable_web_research: enableWebResearch,
        }, ac.signal)
        .then((r) => {
          if (gen !== reqGen.current) return
          setReport(r)
          setErr('')
        })
        .catch((e: unknown) => {
          if (ac.signal.aborted) return
          if (gen !== reqGen.current) return
          setErr(e instanceof Error ? e.message : 'Failed to load context usage')
        })
    }, CONTEXT_USAGE_DEBOUNCE_MS)

    return () => {
      if (timerRef.current != null) window.clearTimeout(timerRef.current)
    }
  }, [
    sessionId,
    draftText,
    pastedBlocks,
    pickedElements,
    browserShots,
    mode,
    model,
    configuredBudget,
    enableWebResearch,
    filesCount,
    refreshKey,
    offline,
  ])

  useEffect(() => () => abortRef.current?.abort(), [])

  if (!sessionId || offline) return null
  if (report?.hidden) return null

  const pct = report?.percent_full
  const tokens = report?.input_tokens
  const windowTokens = report?.window
  const known = report?.window_known !== false
  const labelBits: string[] = []
  if (report?.available && pct != null && tokens != null && windowTokens != null) {
    labelBits.push(`${formatPercent(pct)}`)
    if (known) labelBits.push(`${formatTokens(tokens)} / ${formatTokens(windowTokens)}`)
    else labelBits.push(`${formatTokens(tokens)} tokens`)
  } else if (err) {
    labelBits.push('—')
  } else if (!report) {
    labelBits.push('…')
  } else {
    labelBits.push(report.label || '—')
  }

  const title = report?.label
    || (report?.scope === 'last_usage' ? 'Last request context size' : 'Context usage for the next request')

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-[11px] font-mono text-muted/80 hover:text-accent bg-overlay/40 hover:bg-overlay px-1.5 py-0.5 rounded transition-colors leading-none max-w-[160px] truncate"
        title={title}
        aria-label="Context usage"
      >
        {labelBits.join(' · ')}
      </button>
      {open && report && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 bottom-full mb-1 z-50 w-[300px] max-h-[360px] overflow-y-auto rounded-lg border border-border bg-base shadow-lg p-3 text-xs">
            <p className="font-medium text-fg mb-1">Context usage</p>
            {report.label ? (
              <p className="text-[10px] text-muted mb-2">{report.label}</p>
            ) : null}
            {report.model_maximum !== undefined && report.window < report.model_maximum && (
              <p className="text-[10px] text-muted mb-2">App context budget: {report.window.toLocaleString()} tokens · Model maximum: {report.model_maximum.toLocaleString()}</p>
            )}
            {report.available && report.input_tokens != null ? (
              <>
                <p className="text-lg font-mono mb-1">
                  {formatPercent(report.percent_full)}
                  <span className="text-muted text-sm font-normal ml-2">
                    {formatTokens(report.input_tokens)}
                    {known ? ` / ${formatTokens(report.window)}` : ''}
                  </span>
                </p>
                <div className="h-1.5 rounded-full bg-overlay mb-3 overflow-hidden">
                  <div
                    className="h-full rounded-full bg-accent/80"
                    style={{ width: `${Math.min(100, Math.max(0, report.percent_full || 0))}%` }}
                  />
                </div>
                <dl className="space-y-1 text-[10px] text-muted mb-2">
                  <div className="flex justify-between gap-2">
                    <dt>Model</dt>
                    <dd className="font-mono text-fg truncate max-w-[180px]" title={report.model}>{report.model}</dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt>Scope</dt>
                    <dd className="font-mono text-fg">{report.scope || '—'}</dd>
                  </div>
                  {report.will_compact ? (
                    <div className="flex justify-between gap-2">
                      <dt>Compaction</dt>
                      <dd className="text-fg">will run before send</dd>
                    </div>
                  ) : null}
                  {!known ? (
                    <div className="flex justify-between gap-2">
                      <dt>Window</dt>
                      <dd className="text-fg">estimated (model not in table)</dd>
                    </div>
                  ) : null}
                  <div className="flex justify-between gap-2">
                    <dt>Reserved reply</dt>
                    <dd className="font-mono text-fg">{formatTokens(report.reserved_reply)}</dd>
                  </div>
                </dl>
              </>
            ) : (
              <p className="text-muted mb-2">
                {report.reason === 'claude_agent_per_task'
                  ? 'Agent sizes each task when it runs.'
                  : report.reason === 'grok_no_full_request_counter'
                    ? 'Preview unavailable for this model.'
                    : report.label || 'Preview unavailable.'}
              </p>
            )}
            {report.buckets?.length ? (
              <ul className="space-y-0.5 border-t border-border/50 pt-2">
                {report.buckets.map((b) => (
                  <li key={b.name} className="flex justify-between text-[10px]">
                    <span>{b.name}</span>
                    <span className="font-mono">{formatTokens(b.tokens)}</span>
                  </li>
                ))}
              </ul>
            ) : null}
            {err ? <p className="text-[10px] text-danger mt-2">{err}</p> : null}
          </div>
        </>
      )}
    </div>
  )
}
