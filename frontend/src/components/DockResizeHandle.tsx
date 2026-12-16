import { useCallback, useEffect, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent, type RefObject } from 'react'
import {
  DOCK_DEFAULT, DOCK_MIN,
  clampDockHeight, clearDockHeight, dockMax, heightForKey, readDockHeight, writeDockHeight,
} from '../lib/dockHeight'

/**
 * One height shared by the command output docks (Git and This Mac). `null` means the
 * user has not resized yet: the area fits its content up to DOCK_DEFAULT, as before but
 * taller. Once they drag, it keeps the height they chose and remembers it.
 */
let custom: number | null = readDockHeight()
const subscribers = new Set<() => void>()
const subscribe = (fn: () => void) => { subscribers.add(fn); return () => { subscribers.delete(fn) } }
const snapshot = () => custom
function publish(next: number | null, persist: boolean) {
  custom = next
  subscribers.forEach(fn => fn())
  if (!persist) return
  if (next == null) clearDockHeight()
  else writeDockHeight(next)
}

export function useCommandDockHeight(compact: boolean) {
  const stored = useSyncExternalStore(subscribe, snapshot, snapshot)
  const [viewportH, setViewportH] = useState(() => window.innerHeight)
  useEffect(() => {
    const onResize = () => setViewportH(window.innerHeight)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  const height = stored == null ? null : clampDockHeight(stored, viewportH, compact)
  const setHeight = useCallback(
    (px: number, persist: boolean) => publish(clampDockHeight(px, window.innerHeight, compact), persist),
    [compact],
  )
  const reset = useCallback(() => publish(null, true), [])
  return {
    height,
    setHeight,
    reset,
    max: dockMax(viewportH, compact),
    style: height == null ? { maxHeight: DOCK_DEFAULT } : { height },
  }
}

/**
 * Drag bar on the top edge of a command output area. Follows the WAI-ARIA window
 * splitter pattern: focusable, arrow keys resize, Enter restores the default.
 */
export function DockResizeHandle({
  targetRef, targetId, height, max, compact, label, onResize, onReset,
}: {
  targetRef: RefObject<HTMLElement | null>
  targetId: string
  height: number | null
  max: number
  compact: boolean
  label: string
  onResize: (px: number, persist: boolean) => void
  onReset: () => void
}) {
  const [active, setActive] = useState(false)
  const measured = () => targetRef.current?.getBoundingClientRect().height ?? height ?? DOCK_DEFAULT

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    e.preventDefault()
    const handle = e.currentTarget
    handle.setPointerCapture(e.pointerId)
    const startY = e.clientY
    const startH = measured()
    setActive(true)
    document.body.style.userSelect = 'none'
    const move = (ev: globalThis.PointerEvent) => onResize(startH + (startY - ev.clientY), false)
    const up = (ev: globalThis.PointerEvent) => {
      try { handle.releasePointerCapture(ev.pointerId) } catch { /* already released */ }
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', up)
      handle.removeEventListener('pointercancel', up)
      document.body.style.userSelect = ''
      setActive(false)
      onResize(startH + (startY - ev.clientY), true)
    }
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', up)
    handle.addEventListener('pointercancel', up)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      onReset()
      return
    }
    const next = heightForKey(e.key, measured(), window.innerHeight, compact)
    if (next == null) return
    e.preventDefault()
    onResize(next, true)
  }

  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label={label}
      aria-controls={targetId}
      aria-valuemin={DOCK_MIN}
      aria-valuemax={max}
      aria-valuenow={Math.round(height ?? DOCK_DEFAULT)}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
      onDoubleClick={onReset}
      className="group relative z-10 flex h-3 w-full shrink-0 cursor-row-resize touch-none items-center justify-center outline-none"
    >
      <span
        className={`h-[3px] w-12 rounded-full transition-colors ${
          active ? 'bg-accent' : 'bg-white/25 group-hover:bg-white/60 group-focus-visible:bg-accent'
        }`}
      />
    </div>
  )
}
