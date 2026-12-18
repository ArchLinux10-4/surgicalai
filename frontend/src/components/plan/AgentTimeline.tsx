import { useEffect, useState } from 'react'
import Terminal from '@mui/icons-material/Terminal'
import { api } from '../../api/client'
import { BuildFileCard, ShimmerText, useBuildRun } from '../../buildux'
import { isTerminalStatus } from '../../buildux/types'
import { LiveEditCard } from '../LiveEditCard'
import { PlanLinkCards } from './PlanLinkCards'
import { AssistantMarkdown } from '../AssistantMarkdown'
import { WorkNotes } from '../WorkNotes'
import { openingStatus, workView } from '../../lib/workNotes'
import { formatDuration, planHitsFromRows } from '../../lib/toolActivity'
import { processStatusLabel, selectSessionRows } from '../../lib/processes'
import { textRange, type TimelineSegment } from '../../lib/streamTimeline'
import { stripAnsi } from '../../lib/ansi'
import { useAppStore } from '../../stores/appStore'
import { useProcessStore } from '../../stores/processStore'
import type { ToolRow } from '../../types'

/**
 * Plan-pane live column. Order is the client timeline, not the chat bubble stack.
 * After the stream ends this component unmounts with the live state; saved
 * messages do not carry the interleaved order.
 */

const EMPTY: TimelineSegment[] = []
const TERMINAL_KINDS = new Set(['local', 'git', 'aws', 'process'])

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [active])
  return now
}

function ThoughtRow({ text, startedAt, endedAt, now }: { text: string; startedAt: number; endedAt: number | null; now: number }) {
  const [open, setOpen] = useState(false)
  const live = endedAt == null
  const ms = Math.max(0, (endedAt ?? now) - startedAt)
  const label = live ? 'Thinking' : `Thought for ${formatDuration(ms) || '0.0s'}`
  return (
    <div className="my-1.5">
      <button type="button" className="text-[12px] text-muted hover:text-ink" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? '▾' : '▸'} {label}
      </button>
      {open && text ? (
        <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap pl-4 font-mono text-[11px] text-muted">{text}</pre>
      ) : null}
    </div>
  )
}

function ExploreRow({ row, now }: { row: ToolRow; now: number }) {
  const live = row.status === 'running' || row.status === 'waiting'
  const elapsed = live
    ? formatDuration(Math.max(0, now - row.startedAt))
    : (typeof row.ms === 'number' ? formatDuration(row.ms) : '')
  return (
    <div className="flex items-center gap-2 py-1 text-[12px]">
      <span className="min-w-0 flex-1 truncate text-ink/85">{live ? row.label : (row.doneLabel || row.label)}</span>
      {row.target ? <span className="min-w-0 max-w-[46%] truncate font-mono text-[11px] text-muted" title={row.target}>{row.target}</span> : null}
      <span className="shrink-0 tabular-nums text-[10px] text-muted">{elapsed}</span>
      <span className="w-3 text-center text-[11px]">
        {row.status === 'running' || row.status === 'waiting' ? '·' : row.status === 'failed' ? '✕' : '✓'}
      </span>
    </div>
  )
}

export function AgentTerminalCard({ row, sessionId }: { row: ToolRow; sessionId: string }) {
  const [open, setOpen] = useState(row.status === 'running')
  const [output, setOutput] = useState('')
  const now = useNow(row.status === 'running' || row.status === 'waiting')
  const processes = useProcessStore((s) => selectSessionRows(s.bySession, sessionId))
  const refresh = useProcessStore((s) => s.refresh)
  const stop = useProcessStore((s) => s.stop)
  const match = row.kind === 'process'
    ? processes.find((proc) => {
      const cmd = (proc.command || proc.name || '').trim()
      const target = (row.target || '').trim()
      if (!cmd || !target) return proc.status === 'running'
      return cmd === target || cmd.startsWith(target) || target.startsWith(cmd)
    }) || processes.find((proc) => proc.status === 'running')
    : undefined
  const live = row.status === 'running' || row.status === 'waiting' || match?.status === 'running'
  const settledMs = typeof row.ms === 'number'
    ? Math.max(0, row.ms)
    : (row.endedAt && row.startedAt > 0 ? Math.max(0, row.endedAt - row.startedAt) : null)
  const elapsed = live && row.startedAt > 0
    ? formatDuration(Math.max(0, now - row.startedAt))
    : (settledMs == null ? '' : formatDuration(settledMs))
  const command = row.target || match?.command || row.label

  useEffect(() => {
    if (row.kind !== 'process' || !sessionId) return
    void refresh(sessionId)
  }, [row.kind, sessionId, refresh, row.status])

  useEffect(() => {
    if (!open || !match || match.status !== 'running') return
    let cancelled = false
    const run = async () => {
      try {
        const res = await api.processes.output(match.id, 0)
        if (!cancelled) setOutput(stripAnsi(String(res.plain || res.text || '')))
      } catch { /* output is optional */ }
    }
    void run()
    const id = window.setInterval(run, 2000)
    return () => { cancelled = true; window.clearInterval(id) }
  }, [open, match?.id, match?.status])

  const preview = (row.preview || '').trim()
  const body = output || preview
  return (
    <section className="my-2 overflow-hidden rounded-xl border border-border bg-base">
      <button type="button" className="flex w-full items-center gap-2 px-3 py-2 text-left" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <Terminal sx={{ fontSize: 14 }} className="shrink-0 text-muted" />
        <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-ink" title={command}>{command}</span>
        {match ? <span className="shrink-0 text-[10px] text-muted">{processStatusLabel(match)}</span> : null}
        <span className="shrink-0 tabular-nums text-[10px] text-muted">{elapsed}</span>
        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${live ? 'animate-pulse bg-accent' : row.status === 'failed' ? 'bg-danger' : 'bg-success'}`} />
      </button>
      {open ? (
        <div className="border-t border-border/60 px-3 py-2">
          {row.summary ? <div className="mb-1 text-[12px] text-ink/80">{row.summary}</div> : null}
          {body ? (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-muted">{body}</pre>
          ) : (
            <div className="text-[11px] text-muted">{live ? 'Running…' : 'No output captured.'}</div>
          )}
          {match?.status === 'running' ? (
            <button type="button" className="mt-2 text-[11px] text-muted hover:text-ink" onClick={() => { void stop(match.id) }}>
              Stop
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}

export function AgentTimeline({ sessionId, content }: { sessionId: string; content: string }) {
  const segments = useAppStore((s) => (sessionId ? s.sessionTimeline[sessionId] : undefined)) || EMPTY
  const rows = useAppStore((s) => (sessionId ? s.toolActivity[sessionId]?.rows : undefined))
  const liveMap = useAppStore((s) => (sessionId ? s.liveEdits[sessionId] : undefined))
  const run = useBuildRun(sessionId)
  const now = useNow(segments.some((seg) => seg.kind === 'thinking' && seg.endedAt == null) || (rows || []).some((row) => row.status === 'running'))
  const byId = new Map((rows || []).map((row) => [row.id, row]))
  const working = !!run && !isTerminalStatus(run.status)

  return (
    <div className="px-3 py-2">
      {segments.map((seg, index) => {
        if (seg.kind === 'thinking') {
          return <ThoughtRow key={seg.id} text={seg.text} startedAt={seg.startedAt} endedAt={seg.endedAt} now={now} />
        }
        if (seg.kind === 'tool') {
          const row = byId.get(seg.id)
          if (!row) return null
          // Native text already has its own segment. Buffered providers do not.
          const notes = row.inReply && !row.taskId ? [] : workView([row], '', true).notes
          return <div key={seg.id}>
            {notes.length > 0 && <WorkNotes notes={notes} live waiting={row.status === 'waiting' || row.status === 'stopped'} />}
            {TERMINAL_KINDS.has(row.kind) ? <AgentTerminalCard row={row} sessionId={sessionId} /> : <ExploreRow row={row} now={now} />}
          </div>
        }
        if (seg.kind === 'edit') {
          const card = liveMap?.[seg.id]
          if (!card) return null
          return <LiveEditCard key={seg.id} card={card} />
        }
        if (seg.kind === 'build_card') {
          const card = run?.cards.find((item) => item.id === seg.id)
          if (!card || card.status === 'dropped') return null
          return <BuildFileCard key={seg.id} card={card} />
        }
        const range = textRange(segments, index, content.length)
        const slice = content.slice(range.from, range.to)
        if (!slice) return null
        const next = segments[index + 1]
        const row = next?.kind === 'tool' ? byId.get(next.id) : undefined
        if (row?.inReply && !row.taskId && row.publicUpdate && slice.trim() === 'Update: ' + row.publicUpdate) {
          return <WorkNotes key={seg.id} notes={[{ id: row.id, text: row.publicUpdate }]} live waiting={row.status === 'waiting' || row.status === 'stopped'} />
        }
        const lastText = segments.slice(index + 1).every((item) => item.kind !== 'text')
        return <AssistantMarkdown key={seg.id} text={slice} streaming={lastText} />
      })}
      {segments.length === 0 && working ? <ShimmerText text={run?.thinking ? 'Thinking' : (run?.detail || 'Working')} /> : null}
      {!working && !segments.length && !content && <p role="status" className="text-[13px] text-muted">{openingStatus('plan')}</p>}
      <PlanLinkCards hits={planHitsFromRows(rows, content)} />
    </div>
  )
}
