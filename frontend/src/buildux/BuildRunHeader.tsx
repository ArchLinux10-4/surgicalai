import { useEffect, useState } from 'react'
import Check from '@mui/icons-material/Check'
import Close from '@mui/icons-material/Close'
import Construction from '@mui/icons-material/Construction'
import ExpandMore from '@mui/icons-material/ExpandMore'
import { stepCursor } from './buildReducer.ts'
import { nextInPlan } from '../lib/workNotes.ts'
import { useBuildStore } from './buildStore.ts'
import { useAppStore } from '../stores/appStore.ts'
import { BUILD_STOP_REQUESTED } from '../lib/buildCoverage.ts'
import { BuildStepList } from './BuildStepList.tsx'
import { useBuildRun } from './useBuildRun.ts'
import { isTerminalStatus } from './types.ts'
import './build.css'

function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours > 0) return `${hours}h ${minutes}m`
  if (minutes > 0) return `${minutes}m ${seconds.toString().padStart(2, '0')}s`
  return `${seconds}s`
}

function useElapsed(startedAt: number, running: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  const [frozen, setFrozen] = useState<number | null>(null)
  useEffect(() => {
    if (!running) {
      setFrozen((prev) => prev ?? Date.now())
      return
    }
    setFrozen(null)
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [running, startedAt])
  return Math.max(0, (running ? now : (frozen ?? now)) - startedAt)
}

function statusSentence(run: { kind: string; status: string; error: string; files: string[]; added: number; removed: number }, elapsed: string): string {
  if (run.status === 'failed') return run.error || 'Build failed'
  if (run.status === 'stopped') return 'Stopped'
  if (run.status === 'partial') return `Incomplete · ${elapsed}`
  // Preview counts include rejected attempts and are not saved-file totals.
  if (run.kind === 'plan') return `Build complete · ${elapsed}`
  const files = run.files.length
  return `Built ${files} file${files === 1 ? '' : 's'} · +${run.added} −${run.removed} · ${elapsed}`
}

export function BuildRunHeader({ sessionId, fileOnly = false }: { sessionId: string | null; fileOnly?: boolean }) {
  const run = useBuildRun(sessionId)
  const stopping = useAppStore(s => !!sessionId && s.planBuildErrorBySession[sessionId] === BUILD_STOP_REQUESTED)
  const dismiss = useBuildStore((state) => state.dismiss)
  const [open, setOpen] = useState(false)
  const [flash, setFlash] = useState(false)
  const terminal = !!run && isTerminalStatus(run.status)
  const elapsedMs = useElapsed(run?.startedAt ?? 0, !!run && !terminal)
  const elapsed = formatElapsed(elapsedMs)

  useEffect(() => {
    if (!run || run.status !== 'done') return
    setFlash(true)
    const id = window.setTimeout(() => setFlash(false), 700)
    return () => window.clearTimeout(id)
  }, [run?.status, run?.startedAt])

  if (!run?.visible || !sessionId || (fileOnly && !run.fileProgress)) return null
  const progress = !terminal && run.fileProgress ? (stopping ? BUILD_STOP_REQUESTED : run.fileProgress) : ''
  const cursor = stepCursor(run)
  const next = !progress && !open && nextInPlan(run)
  const working = !terminal
  // A terminal cursor points at the last attempted step, not the number
  // completed. In particular, never paint 100% on an incomplete segment.
  const incomplete = terminal && run.status !== 'done'
  const count = incomplete ? run.steps.filter(step => step.status === 'done').length : cursor.n
  const hideMeter = !!progress || (incomplete && count === cursor.total)
  const width = hideMeter ? 0 : cursor.total > 0 ? Math.round((count / cursor.total) * 100) : (working ? 12 : 100)
  const rowLabel = terminal ? statusSentence(run, elapsed) : (cursor.total > 0 ? `Step ${cursor.n}: ${cursor.label}` : (run.detail || 'Working'))
  const tone = run.status === 'failed' ? 'border-danger/50' : run.status === 'partial' ? 'border-warning/50' : flash ? 'bld-flash' : ''

  return (
    <div className={`bld-header sticky top-0 z-20 mx-3 mt-2 overflow-hidden rounded-xl ${tone}`} style={{ top: 'env(safe-area-inset-top)' }}>
      <div className="flex min-h-[44px] items-center gap-2 px-3 pt-2">
        <span className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border/70 px-1.5 py-0.5 text-[11px] font-semibold text-ink">
          <Construction sx={{ fontSize: 14 }} />
          Build
        </span>
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink" title={run.title}>{run.title}</span>
        <span className="shrink-0 font-mono text-[11px] text-muted">{elapsed}</span>
        {cursor.total > 0 ? (
          <button
            type="button"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-overlay hover:text-ink"
            aria-expanded={open}
            aria-label={open ? 'Hide steps' : 'Show steps'}
            onClick={() => setOpen((value) => !value)}
          >
            <ExpandMore sx={{ fontSize: 18 }} style={{ transform: open ? 'rotate(180deg)' : undefined }} />
          </button>
        ) : null}
        {terminal ? (
          <button
            type="button"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-overlay hover:text-ink"
            aria-label="Dismiss build"
            onClick={() => dismiss(sessionId)}
          >
            <Close sx={{ fontSize: 16 }} />
          </button>
        ) : null}
      </div>
      <button
        type="button"
        className="flex min-h-[44px] w-full items-center gap-2 px-3 pb-2 text-left"
        aria-expanded={open}
        onClick={() => cursor.total > 0 && setOpen((value) => !value)}
      >
        <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center" aria-hidden>
          {run.status === 'done' ? <Check className="bld-pop text-success" sx={{ fontSize: 16 }} /> : (
            <span className={`h-2 w-2 rounded-full ${run.status === 'failed' ? 'bg-danger' : run.status === 'partial' ? 'bg-warning' : run.status === 'stopped' ? 'bg-muted' : 'animate-pulse bg-accent'}`} />
          )}
        </span>
        <span key={progress ? 'file' : terminal ? run.status : cursor.label} className={`bld-label min-w-0 flex-1 text-[13px] text-ink ${progress ? '[overflow-wrap:anywhere]' : 'truncate'}`} role="status" aria-live="polite" aria-atomic="true">
          {progress || rowLabel}
          {next && <span className="mt-0.5 block truncate text-[12px] text-muted" title={next}>Next in plan: {next}</span>}
        </span>
        {cursor.total > 0 && !hideMeter ? (
          <span className="shrink-0 font-mono text-[12px] text-muted">{count}/{cursor.total}</span>
        ) : null}
      </button>
      <div className="relative h-0.5 bg-border/40">
        <div className="bld-meter relative h-full overflow-hidden bg-accent" style={{ width: `${width}%` }}>
          {working ? <span className="meter-sweep" /> : null}
        </div>
      </div>
      {open && cursor.total > 0 ? <BuildStepList steps={run.steps} current={cursor.n} /> : null}
    </div>
  )
}
