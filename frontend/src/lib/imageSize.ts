/** OpenAI gpt-image-2 custom size limits (must stay in sync with backend images.py). */
const MAX_EDGE = 3840
const MIN_PIXELS = 655_360
const MAX_PIXELS = 8_294_400
const MAX_RATIO = 2.9 // under API 3:1 so 16px rounding cannot exceed it
const TARGET_MIN = 1024 * 1024
const TARGET_MAX = 2048 * 2048

const round16 = (n: number) => Math.max(16, Math.round(n / 16) * 16)

export function isValidImageSize(w: number, h: number): boolean {
  return (
    w % 16 === 0 &&
    h % 16 === 0 &&
    Math.max(w, h) <= MAX_EDGE &&
    w * h >= MIN_PIXELS &&
    w * h <= MAX_PIXELS &&
    Math.max(w, h) <= 3 * Math.min(w, h)
  )
}

/** "WIDTHxHEIGHT" preserving aspect ratio, or null if input is unusable. */
export function computeMatchSize(width?: number, height?: number): string | null {
  if (!width || !height || width <= 0 || height <= 0) return null
  const ratio = Math.min(MAX_RATIO, Math.max(1 / MAX_RATIO, width / height))
  const area = Math.min(TARGET_MAX, Math.max(TARGET_MIN, width * height))
  const h = Math.sqrt(area / ratio)
  let W = round16(h * ratio)
  let H = round16(h)
  while (W * H > TARGET_MAX && W > 16 && H > 16) {
    if (W >= H) W -= 16
    else H -= 16
  }
  return isValidImageSize(W, H) ? `${W}x${H}` : null
}