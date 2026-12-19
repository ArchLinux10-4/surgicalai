import { useEffect, useState } from 'react'
import { useAppStore } from '../stores/appStore'
import { activeRepair, elapsed, repairLabel } from '../lib/healProgress'

/** Pinned outside the transcript: reply text, collapsed tools and an absent
 * provisional diff must not conceal a long-running repair. */
export function RepairProgress({ sessionId, onStop }: { sessionId: string; onStop: () => void }) {
  const frame = useAppStore(s => activeRepair(s.qaProgress[sessionId], s.qaNotes[sessionId]))
  const [now, setNow] = useState(Date.now)
  const active = !!frame
  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [active, sessionId])
  if (!frame) return null
  const target = [frame.filename?.split?.('/').pop(), frame.symbol].filter(Boolean).join(' · ')
  const quiet = now - frame.updatedAt > 45000
  return (
    <div className="mx-3 mt-2 flex shrink-0 items-center gap-2 rounded-xl border border-accent/25 bg-accent/5 px-3 py-2 text-xs">
      <div className="min-w-0 flex-1">
        <div role="status" className="space-y-0.5">
          <div className="truncate font-semibold" title={frame.filename}>
            <span className="text-accent">Fixing</span> {target || 'proposed changes'}
          </div>
          <div className="tabular-nums">{repairLabel(frame)}</div>
          {frame.detail && <div className="truncate text-muted" title={frame.detail}>{frame.detail}</div>}
        </div>
        <div className="mt-0.5 text-[11px] tabular-nums text-muted">
          {elapsed(now, frame.at)} elapsed · Not applied
          {quiet && <span className="text-warning"> · Last update {elapsed(now, frame.updatedAt)} ago</span>}
          {frame.model && <span className="hidden md:inline"> · {frame.model}</span>}
        </div>
      </div>
      <button type="button" onClick={onStop} aria-label="Stop this turn" className="min-h-10 rounded-lg bg-danger/10 px-3 font-semibold text-danger hover:bg-danger/20">Stop</button>
    </div>
  )
}
