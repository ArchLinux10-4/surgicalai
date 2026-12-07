/** Same rules as the backend address bar: localhost stays http, everything else https. */
export function normalizeUrl(raw: string): string {
  const text = raw.trim()
  if (!text) return ''
  const lower = text.toLowerCase()
  if (lower.startsWith('http://') || lower.startsWith('https://') || lower.startsWith('about:')) return text
  if (/^(localhost|127\.0\.0\.1|0\.0\.0\.0)(:\d+)?(\/|$)/.test(lower)) return `http://${text}`
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(text)) return text
  return `https://${text}`
}

/** Alt=1, Ctrl=2, Meta=4, Shift=8. Matches the browser's CDP modifier bitmask. */
export function modifierMask(e: { altKey: boolean; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }): number {
  return (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0)
}

export function buttonName(button: number): string {
  if (button === 1) return 'middle'
  if (button === 2) return 'right'
  return 'left'
}

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '0.0.0.0'])

export function isLocalPreviewHost(raw: string): boolean {
  const url = normalizeUrl(raw)
  if (!url) return false
  try {
    return LOCAL_HOSTS.has(new URL(url).hostname.toLowerCase())
  } catch {
    return false
  }
}

/** Wheel deltas in CSS pixels for CDP. */
export function normalizeWheel(ev: { deltaX: number; deltaY: number; deltaMode: number }, viewportH: number): { dx: number; dy: number } {
  const line = 16
  const page = Math.max(1, viewportH || 800)
  const scale = (n: number, mode: number) => {
    if (mode === 1) return n * line
    if (mode === 2) return n * page
    return n
  }
  return {
    dx: scale(ev.deltaX, ev.deltaMode),
    dy: scale(ev.deltaY, ev.deltaMode),
  }
}

export type KeyRoute =
  | { kind: 'passthrough' }
  | { kind: 'copy'; cut: boolean }
  | { kind: 'ui'; action: 'focusAddress' | 'reload' | 'pickOff' | 'debugOverlay' }
  | { kind: 'cdp'; commands?: string[] }

export function classifyKeyDown(ev: {
  key: string
  metaKey: boolean
  ctrlKey: boolean
  altKey: boolean
  shiftKey: boolean
}): KeyRoute {
  const mod = ev.metaKey || ev.ctrlKey
  const key = ev.key.toLowerCase()
  if (mod && ev.shiftKey && key === 'd') return { kind: 'ui', action: 'debugOverlay' }
  if (mod && key === 'l') return { kind: 'ui', action: 'focusAddress' }
  if (mod && !ev.shiftKey && key === 'r') return { kind: 'ui', action: 'reload' }
  if (ev.key === 'Escape') return { kind: 'ui', action: 'pickOff' }
  if (mod && key === 'v') return { kind: 'passthrough' }
  if (mod && (key === 'c' || key === 'x')) return { kind: 'copy', cut: key === 'x' }
  if (mod && key === 'a') return { kind: 'cdp', commands: ['selectAll'] }
  if (mod && key === 'z' && !ev.shiftKey) return { kind: 'cdp', commands: ['undo'] }
  if (mod && (key === 'y' || (key === 'z' && ev.shiftKey))) return { kind: 'cdp', commands: ['redo'] }
  return { kind: 'cdp' }
}