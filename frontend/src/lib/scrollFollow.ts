export const AT_BOTTOM_PX = 2
export const REPIN_PX = 48
export const SHOW_JUMP_PX = 120

export interface ScrollMetrics {
  scrollTop: number
  scrollHeight: number
  clientHeight: number
}

export function distanceFromBottom(m: ScrollMetrics): number {
  return Math.max(0, m.scrollHeight - m.scrollTop - m.clientHeight)
}

export function nextPinned(i: ScrollMetrics & { pinned: boolean; prevTop: number }): boolean {
  const dist = distanceFromBottom(i)
  if (dist <= AT_BOTTOM_PX) return true
  if (i.scrollTop < i.prevTop) return false
  if (dist <= REPIN_PX) return true
  return i.pinned
}

export function shouldShowJump(pinned: boolean, dist: number): boolean {
  return !pinned && dist > SHOW_JUMP_PX
}