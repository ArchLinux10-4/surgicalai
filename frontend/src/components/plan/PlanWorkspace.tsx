import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useAppStore } from '../../stores/appStore'
import { PlanDocument } from './PlanDocument'
import { BuildRunHeader } from '../../buildux'

const WIDTH_KEY = 'surgicalai:planAgentWidth'
const AGENT_MIN = 360
const AGENT_MAX = 560
const AGENT_DEFAULT = 420
const STACK_BELOW = 900

function loadWidth(): number {
  try {
    const saved = Number(localStorage.getItem(WIDTH_KEY))
    if (Number.isFinite(saved) && saved >= AGENT_MIN && saved <= AGENT_MAX) return saved
  } catch { /* private mode */ }
  return AGENT_DEFAULT
}

export function PlanSplit({
  active,
  planId,
  children,
}: {
  active: boolean
  planId: string | null
  children: ReactNode
}) {
  if (!active || !planId) return <>{children}</>
  return <PlanWorkspace planId={planId}>{children}</PlanWorkspace>
}

export function PlanWorkspace({ planId, children }: { planId: string; children: ReactNode }) {
  const orphaned = useAppStore((s) => !!s.planMeta[planId]?.orphaned)
  const sessionId = useAppStore(s => s.planMeta[planId]?.sessionId || null)
  const rootRef = useRef<HTMLDivElement>(null)
  const [stacked, setStacked] = useState(false)
  const [showDoc, setShowDoc] = useState(true)
  const [agentWidth, setAgentWidth] = useState(loadWidth)
  const widthRef = useRef(agentWidth)
  widthRef.current = agentWidth

  useEffect(() => {
    const el = rootRef.current
    if (!el) return
    const apply = (width: number) => {
      const next = width < STACK_BELOW
      setStacked(next)
      if (!next) setShowDoc(true)
    }
    apply(el.clientWidth)
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width || 0
      apply(width)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const onDragStart = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    const startX = e.clientX
    const startW = widthRef.current
    const onMove = (ev: MouseEvent) => {
      const next = Math.min(AGENT_MAX, Math.max(AGENT_MIN, startW + (startX - ev.clientX)))
      setAgentWidth(next)
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      try { localStorage.setItem(WIDTH_KEY, String(widthRef.current)) } catch { /* private mode */ }
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }, [])

  const agent = (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      {orphaned ? (
        <p className="border-b border-border px-4 py-2 text-[12px] text-muted">
          This plan&apos;s chat was deleted. Continue in a new chat, attach the files, then Build.
        </p>
      ) : null}
      {children}
    </div>
  )

  return (
    <div ref={rootRef} className="flex min-h-0 min-w-0 flex-1">
      {stacked ? (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="flex shrink-0 gap-1 border-b border-border px-2 py-1">
            <button
              type="button"
              className={`rounded-md px-2 py-0.5 text-[12px] font-semibold ${showDoc ? 'bg-overlay text-ink' : 'text-muted'}`}
              onClick={() => setShowDoc(true)}
            >
              Document
            </button>
            <button
              type="button"
              className={`rounded-md px-2 py-0.5 text-[12px] font-semibold ${!showDoc ? 'bg-overlay text-ink' : 'text-muted'}`}
              onClick={() => setShowDoc(false)}
            >
              Agent
            </button>
          </div>
          {showDoc && !orphaned && <BuildRunHeader sessionId={sessionId} fileOnly />}
          {showDoc ? <PlanDocument planId={planId} /> : agent}
        </div>
      ) : (
        <>
          <PlanDocument planId={planId} />
          <div
            onMouseDown={onDragStart}
            className="group relative z-10 w-1 shrink-0 cursor-col-resize hover:bg-accent/40 active:bg-accent/60"
            title="Drag to resize agent pane"
          />
          <div className="flex min-h-0 shrink-0 flex-col border-l border-border" style={{ width: agentWidth }}>
            {agent}
          </div>
        </>
      )}
    </div>
  )
}
