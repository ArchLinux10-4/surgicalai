/**
 * Capture the SurgicalAI UI as a JPEG data-URL (without the data: prefix).
 * Uses html-to-image when available; falls back to a blank refusal otherwise.
 *
 * Important: never pass html-to-image `width`/`height` to "cap" size. Those
 * options rewrite the cloned node's CSS box and reflow the flex layout, which
 * crushes the right pane on windows wider than the cap. Downscale with
 * canvasWidth/canvasHeight only — that keeps on-screen proportions.
 */

const MAX_WIDTH = 1280
const JPEG_QUALITY = 0.7

function pickRoot(): HTMLElement {
  return (
    document.querySelector('[data-app-root]') as HTMLElement | null
  ) || (document.getElementById('root') as HTMLElement | null)
    || document.body
}

/** Strip the data:image/jpeg;base64, prefix. */
function toRawB64(dataUrl: string): string {
  const i = dataUrl.indexOf(',')
  return i >= 0 ? dataUrl.slice(i + 1) : dataUrl
}

export type CaptureJpegOptionsInput = {
  clientWidth: number
  clientHeight: number
  innerWidth: number
  innerHeight: number
  devicePixelRatio: number
  maxWidth?: number
  quality?: number
}

/**
 * Build html-to-image options for a full-window capture.
 * Exported for unit tests — keeps the no-reflow contract locked in.
 */
export function buildCaptureJpegOptions(input: CaptureJpegOptionsInput): {
  quality: number
  pixelRatio: number
  cacheBust: true
  canvasWidth?: number
  canvasHeight?: number
} {
  const maxWidth = input.maxWidth ?? MAX_WIDTH
  const fullW = input.clientWidth || input.innerWidth
  const fullH = input.clientHeight || input.innerHeight
  const scale = fullW > maxWidth ? maxWidth / fullW : 1
  const base = {
    quality: input.quality ?? JPEG_QUALITY,
    pixelRatio: Math.min(input.devicePixelRatio || 1, 2),
    cacheBust: true as const,
  }
  if (scale >= 1 || !(fullW > 0) || !(fullH > 0)) return base
  return {
    ...base,
    canvasWidth: Math.round(fullW * scale),
    canvasHeight: Math.round(fullH * scale),
  }
}

export async function captureAppViewportJpegB64(): Promise<string> {
  const node = pickRoot()
  const { toJpeg } = await import('html-to-image')
  const opts = buildCaptureJpegOptions({
    clientWidth: node.clientWidth,
    clientHeight: node.clientHeight,
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    devicePixelRatio: window.devicePixelRatio || 1,
  })
  const dataUrl = await toJpeg(node, {
    ...opts,
    filter: (el) => {
      if (!(el instanceof HTMLElement)) return true
      // Skip the approval dock itself so it is not in the shot.
      if (el.dataset?.appCaptureDock === '1') return false
      return true
    },
  })
  return toRawB64(dataUrl)
}
