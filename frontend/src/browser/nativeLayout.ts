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