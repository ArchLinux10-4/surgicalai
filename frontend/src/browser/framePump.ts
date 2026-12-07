/** Drop every binary frame that arrives while one is still decoding, keeping the newest. */

export interface FrameGate {
  decoding: boolean
  pending: ArrayBuffer | null
}

export function createFrameGate(): FrameGate {
  return { decoding: false, pending: null }
}

/** Returns the buffer to decode now, or null when this frame only replaces the pending one. */
export function takeBinaryFrame(gate: FrameGate, buf: ArrayBuffer): ArrayBuffer | null {
  if (gate.decoding) {
    gate.pending = buf
    recordDropped()
    return null
  }
  gate.decoding = true
  return buf
}

/** After a decode finishes, the newest frame that arrived during it, or null. */
export function nextBinaryFrame(gate: FrameGate): ArrayBuffer | null {
  const pending = gate.pending
  gate.pending = null
  if (!pending) {
    gate.decoding = false
    return null
  }
  return pending
}

let paint: ((bmp: ImageBitmap) => void) | null = null
let clearPaint: (() => void) | null = null

export function setFramePainter(
  fn: ((bmp: ImageBitmap) => void) | null,
  clear?: (() => void) | null,
) {
  paint = fn
  clearPaint = clear || null
}

export function paintFrame(bmp: ImageBitmap) {
  if (paint) paint(bmp)
  else bmp.close()
}

export function clearPaintedFrame() {
  clearPaint?.()
}

export interface FrameMetrics {
  fps: number
  lastKb: number
  decodeMs: number
  dropped: number
  sharpFrames: number
  snapshotFrames: number
  inputPhotonMs: number | null
  inputPhotonMedian: number | null
}

let frameTimes: number[] = []
let lastPaintAt = 0
let lastKb = 0
let lastDecodeMs = 0
let dropped = 0
let sharpFrames = 0
let snapshotFrames = 0
let lastInputAt: number | null = null
const photonSamples: number[] = []

export function noteInputAt(ts = performance.now()) {
  lastInputAt = ts
}

export function recordDropped() {
  dropped += 1
}

export function recordDecode(
  bytes: number,
  ms: number,
  meta?: { sharp?: boolean; snapshot?: boolean },
) {
  lastKb = bytes / 1024
  lastDecodeMs = ms
  if (meta?.snapshot) snapshotFrames += 1
  if (meta?.sharp) sharpFrames += 1
}

export function recordPaintComplete() {
  const now = performance.now()
  if (lastInputAt != null) {
    photonSamples.push(now - lastInputAt)
    if (photonSamples.length > 20) photonSamples.shift()
    lastInputAt = null
  }
  if (lastPaintAt) frameTimes.push(now - lastPaintAt)
  if (frameTimes.length > 60) frameTimes.shift()
  lastPaintAt = now
}

function median(nums: number[]): number | null {
  if (!nums.length) return null
  const sorted = [...nums].sort((a, b) => a - b)
  const mid = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

export function snapshotFrameMetrics(): FrameMetrics {
  const intervals = frameTimes.filter((n) => n > 0)
  const avg = intervals.length ? intervals.reduce((a, b) => a + b, 0) / intervals.length : 0
  const fps = avg > 0 ? 1000 / avg : 0
  return {
    fps,
    lastKb,
    decodeMs: lastDecodeMs,
    dropped,
    sharpFrames,
    snapshotFrames,
    inputPhotonMs: photonSamples.length ? photonSamples[photonSamples.length - 1] : null,
    inputPhotonMedian: median(photonSamples),
  }
}