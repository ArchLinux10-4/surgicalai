import { useEffect, useRef, type ReactNode } from 'react'

/**
 * Shared look for every "the agent needs your approval" row, so it cannot be missed.
 * The agent run is paused while one of these is on screen and stays paused until the
 * user decides. There is no timeout.
 */
export function ApprovalFrame({
  source, danger = false, children,
}: {
  /** Which tool is asking, e.g. "Git" or "This Mac". */
  source: string
  /** Use for destructive or irreversible requests. */
  danger?: boolean
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // Bring it into view without taking keyboard focus from the chat box.
    ref.current?.scrollIntoView?.({ block: 'nearest' })
  }, [])
  const tone = danger
    ? 'border-danger bg-danger/[0.12]'
    : 'border-[#ff9900] bg-[#ff9900]/[0.12]'
  const accent = danger ? 'text-danger' : 'text-[#ffad33]'
  const dot = danger ? 'bg-danger' : 'bg-[#ff9900]'
  // The frame paints its own dark base and uses fixed light text. The command docks it
  // lives in are dark in both themes, so theme-dependent text colours (near-black in the
  // light theme) would make the buttons unreadable.
  return (
    <div className="bg-[#0c1014]">
      <div
        ref={ref}
        role="alert"
        data-approval-needed="1"
        className={`animate-slide-up border-y border-l-4 border-y-white/10 shadow-[0_-6px_18px_rgba(0,0,0,0.35)] motion-reduce:animate-none ${tone}`}
      >
        <div className={`flex flex-wrap items-center gap-x-2 px-3 pt-2 text-[12px] font-bold uppercase tracking-wide ${accent}`}>
          <span aria-hidden className={`inline-block h-2 w-2 rounded-full animate-pulse-soft motion-reduce:animate-none ${dot}`} />
          <span>Approval needed</span>
          <span className="font-medium normal-case tracking-normal text-[#d6d6d6]">
            {source} · the agent is paused until you decide
          </span>
        </div>
        <div className="px-3 pb-2.5 pt-1.5">{children}</div>
      </div>
    </div>
  )
}

const BTN = 'shrink-0 rounded-md px-3 py-1.5 text-[12px] font-bold disabled:opacity-40'

/** The one action that lets the agent continue. */
export function approveButtonClass(danger = false): string {
  return danger
    ? `${BTN} bg-danger text-white hover:brightness-110`
    : `${BTN} bg-[#ff9900] text-black hover:bg-[#ffad33]`
}

export const secondaryButtonClass = `${BTN} border border-white/25 font-semibold text-[#e6edf3] hover:bg-white/10`

export const rejectButtonClass = `${BTN} border border-red-400 bg-red-500/10 text-red-200 hover:bg-red-500/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-300`
