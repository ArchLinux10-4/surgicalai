export interface DomRect {
  x: number
  y: number
  width: number
  height: number
}

export function samplePoints(rect: DomRect, step = 48, cap = 400): Array<{ x: number; y: number }> {
  const pts: Array<{ x: number; y: number }> = []
  const cols = Math.max(1, Math.ceil(rect.width / step))
  const rows = Math.max(1, Math.ceil(rect.height / step))
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      if (pts.length >= cap) return pts
      pts.push({
        x: rect.x + ((col + 0.5) * rect.width) / cols,
        y: rect.y + ((row + 0.5) * rect.height) / rows,
      })
    }
  }
  return pts
}

export function rectsIntersect(a: DomRect, b: DomRect): boolean {
  return !(
    a.x + a.width <= b.x
    || b.x + b.width <= a.x
    || a.y + a.height <= b.y
    || b.y + b.height <= a.y
  )
}

export function occludedByRects(host: DomRect, rects: DomRect[]): boolean {
  return rects.some((r) => r.width > 0 && r.height > 0 && rectsIntersect(host, r))
}

export type NativePhase = 'covered' | 'covering' | 'live'

export function nextPhase(phase: NativePhase, cover: boolean): 'covering' | 'live' | 'stay' {
  if (phase === 'live' && cover) return 'covering'
  if (phase === 'covered' && !cover) return 'live'
  return 'stay'
}
/** Where the native page goes inside the panel for a size from the Browser size menu.
 * A size bigger than the panel is scaled down; the site still sees the chosen width and height. */
export function fitViewport(host: DomRect, preset?: { w: number; h: number }) {
  const full = { x: host.x, y: host.y, width: host.width, height: host.height, device: null }
  if (!preset || !(preset.w > 0 && preset.h > 0) || host.width < 1 || host.height < 1) return full
  const scale = Math.min(1, host.width / preset.w, host.height / preset.h)
  const width = preset.w * scale
  const height = preset.h * scale
  return {
    x: host.x + (host.width - width) / 2,
    y: host.y + (host.height - height) / 2,
    width,
    height,
    // At 100% the view is exactly the chosen size, so no override is needed.
    device: scale < 1 ? { width: preset.w, height: preset.h, scale } : null,
  }
}
