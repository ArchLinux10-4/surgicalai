/** Height of the command output area under the chat (Git and This Mac docks). */

export const DOCK_HEIGHT_KEY = 'surgicalai:commandDockHeight'
export const DOCK_MIN = 96
export const DOCK_DEFAULT = 200
export const DOCK_KEY_STEP = 16
export const DOCK_KEY_PAGE = 64

type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

/** Tallest the area may be: most of the window on desktop, less on a phone. */
export function dockMax(viewportH: number, compact = false): number {
  const share = compact ? 0.4 : 0.6
  return Math.max(DOCK_MIN, Math.floor(viewportH * share))
}

export function clampDockHeight(px: number, viewportH: number, compact = false): number {
  if (!Number.isFinite(px)) return DOCK_DEFAULT
  return Math.min(dockMax(viewportH, compact), Math.max(DOCK_MIN, Math.round(px)))
}

export function parseDockHeight(raw: string | null | undefined): number | null {
  if (raw == null || raw.trim() === '') return null
  const n = Number(raw)
  return Number.isFinite(n) && n >= DOCK_MIN && n <= 4000 ? Math.round(n) : null
}

export function readDockHeight(storage?: StorageLike): number | null {
  try {
    return parseDockHeight((storage ?? localStorage).getItem(DOCK_HEIGHT_KEY))
  } catch {
    return null // private browsing
  }
}

export function writeDockHeight(px: number, storage?: StorageLike): void {
  try {
    ;(storage ?? localStorage).setItem(DOCK_HEIGHT_KEY, String(Math.round(px)))
  } catch { /* best effort */ }
}

export function clearDockHeight(storage?: StorageLike): void {
  try {
    ;(storage ?? localStorage).removeItem(DOCK_HEIGHT_KEY)
  } catch { /* best effort */ }
}

/**
 * Keyboard resize for a horizontal splitter whose handle sits on the top edge of the
 * area. Up makes the area taller, as the WAI-ARIA window splitter pattern describes.
 * Returns null when the key is not a resize key.
 */
export function heightForKey(key: string, current: number, viewportH: number, compact = false): number | null {
  const max = dockMax(viewportH, compact)
  switch (key) {
    case 'ArrowUp': return clampDockHeight(current + DOCK_KEY_STEP, viewportH, compact)
    case 'ArrowDown': return clampDockHeight(current - DOCK_KEY_STEP, viewportH, compact)
    case 'PageUp': return clampDockHeight(current + DOCK_KEY_PAGE, viewportH, compact)
    case 'PageDown': return clampDockHeight(current - DOCK_KEY_PAGE, viewportH, compact)
    case 'Home': return DOCK_MIN
    case 'End': return max
    case 'Enter': return clampDockHeight(DOCK_DEFAULT, viewportH, compact)
    default: return null
  }
}
