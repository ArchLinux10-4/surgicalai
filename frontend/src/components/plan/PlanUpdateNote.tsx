import { useEffect, useState } from 'react'
import Check from '@mui/icons-material/Check'
import Close from '@mui/icons-material/Close'
import DescriptionOutlined from '@mui/icons-material/DescriptionOutlined'
import ErrorOutline from '@mui/icons-material/ErrorOutline'
import {
  agoLabel,
  changeRows,
  isSuccessKind,
  noteDetail,
  noteHeadline,
  statusLabel,
  type PlanStatus,
  type PlanUpdateNote,
} from '../../lib/planUpdateNote'

/** Re-renders now and then so "just now" turns into "2 min ago". */
function useNow(intervalMs = 20000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}

const MARK_CLASS: Record<string, string> = {
  '+': 'text-success',
  '−': 'text-danger',
  '~': 'text-accent',
}

export function PlanChangeList({ change, limit = 6 }: { change: PlanUpdateNote['change']; limit?: number }) {
  const { rows, more } = changeRows(change, limit)
  if (!rows.length) return null
  return (
    <ul className="mt-2 space-y-1" aria-label="What changed">
      {rows.map((row, i) => (
        <li key={`${row.mark}${row.text}${i}`} className="flex items-baseline gap-2 text-[12px] leading-snug">
          <span className={`w-3 shrink-0 text-center font-mono font-semibold ${MARK_CLASS[row.mark]}`} aria-hidden>
            {row.mark}
          </span>
          <span className="min-w-0 text-ink/90">
            <span className="font-mono text-[11px]">{row.text}</span>
            {row.hint ? <span className="text-muted"> — {row.hint}</span> : null}
          </span>
        </li>
      ))}
      {more > 0 ? (
        <li className="pl-5 text-[11px] text-muted">and {more} more</li>
      ) : null}
    </ul>
  )
}

/** Spinner plus the current stage of a Plan turn. */
export function PlanStatusChip({ status }: { status: PlanStatus | null | undefined }) {
  if (!status) return null
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent"
      role="status"
      aria-live="polite"
    >
      <span
        className="h-2.5 w-2.5 rounded-full border-[1.5px] border-accent border-t-transparent animate-spin motion-reduce:animate-none"
        aria-hidden
      />
      {statusLabel(status)}…
    </span>
  )
}

export function PlanVersionChip({ version }: { version: number | null | undefined }) {
  if (!version) return null
  return (
    <span className="rounded-md bg-overlay/60 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-muted" title={`Version ${version}`}>
      v{version}
    </span>
  )
}

/** The chat's record of one Plan turn: created, updated, unchanged, or why not. */
export function PlanUpdateCard({
  note,
  onOpen,
  compact = false,
}: {
  note: PlanUpdateNote
  onOpen?: () => void
  compact?: boolean
}) {
  const ok = isSuccessKind(note.kind)
  const detail = noteDetail(note)
  const showChanges = note.kind === 'updated'
  return (
    <div
      className={`mt-1 rounded-xl border px-3 py-2.5 ${
        ok ? 'border-border bg-surface' : 'border-warning/30 bg-warning/10'
      }`}
      data-testid="plan-update-card"
      data-kind={note.kind}
    >
      <div className="flex items-start gap-2.5">
        <span
          className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full ${
            ok ? 'bg-success/15 text-success' : 'bg-warning/20 text-warning'
          }`}
          aria-hidden
        >
          {ok ? <Check sx={{ fontSize: 14 }} /> : <ErrorOutline sx={{ fontSize: 14 }} />}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-semibold leading-snug text-ink">
            {noteHeadline(note)}
            {note.title && ok ? <span className="font-normal text-muted"> · {note.title}</span> : null}
          </p>
          {detail ? <p className="mt-0.5 text-[12px] leading-snug text-muted">{detail}</p> : null}
          {showChanges && !compact ? <PlanChangeList change={note.change} /> : null}
          {(note.kind === 'created' || note.kind === 'updated') && note.verified ? (
            <p className="mt-1.5 inline-flex items-center gap-1 text-[11px] text-success/90">
              <Check sx={{ fontSize: 12 }} aria-hidden />
              Saved and checked. The Plan tab matches this.
            </p>
          ) : null}
          {(note.kind === 'created' || note.kind === 'updated') && note.verified === false ? (
            <p className="mt-1.5 text-[11px] text-warning">
              Saved, but the check did not match. Reopen the plan to confirm.
            </p>
          ) : null}
        </div>
        {onOpen && ok ? (
          <button
            type="button"
            className="shrink-0 rounded-lg border border-accent/30 px-2.5 py-1 text-[12px] font-semibold text-accent hover:bg-accent/10 min-h-[44px] sm:min-h-0"
            onClick={onOpen}
          >
            Open plan
          </button>
        ) : null}
      </div>
    </div>
  )
}

/**
 * Banner at the top of the plan itself: what the last update changed.
 * Only shown after an actual update in this session; the user can dismiss it.
 */
export function PlanLastChange({
  note,
  at,
}: {
  note: PlanUpdateNote | null | undefined
  at: number | null | undefined
}) {
  const now = useNow()
  const [dismissedAt, setDismissedAt] = useState<number | null>(null)
  if (!note || (note.kind !== 'updated' && note.kind !== 'created')) return null
  if (dismissedAt && dismissedAt === at) return null
  const ago = agoLabel(at, now)
  return (
    <div
      className="mt-3 rounded-lg border border-success/25 bg-success/10 px-3 py-2"
      data-testid="plan-last-change"
    >
      <div className="flex items-center gap-2">
        <DescriptionOutlined sx={{ fontSize: 14 }} className="shrink-0 text-success" aria-hidden />
        <span className="min-w-0 flex-1 text-[12px] font-medium text-ink">
          {note.kind === 'created' ? 'Created' : 'Updated'}
          {note.version ? ` v${note.version}` : ''}
          {ago ? <span className="font-normal text-muted"> · {ago}</span> : null}
        </span>
        <button
          type="button"
          className="shrink-0 rounded p-0.5 text-muted hover:bg-overlay/60 hover:text-ink"
          aria-label="Dismiss"
          onClick={() => setDismissedAt(at || Date.now())}
        >
          <Close sx={{ fontSize: 14 }} />
        </button>
      </div>
      {note.kind === 'updated' ? <PlanChangeList change={note.change} /> : null}
    </div>
  )
}
