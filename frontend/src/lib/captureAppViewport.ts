/**
 * Capture the SurgicalAI UI as a JPEG data-URL (without the data: prefix).
 * Uses html-to-image when available; falls back to a blank refusal otherwise.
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

export async function captureAppViewportJpegB64(): Promise<string> {
  const node = pickRoot()
  const { toJpeg } = await import('html-to-image')
  const width = Math.min(node.scrollWidth || window.innerWidth, MAX_WIDTH)
  const dataUrl = await toJpeg(node, {
    quality: JPEG_QUALITY,
    pixelRatio: Math.min(window.devicePixelRatio || 1, 2),
    width,
    cacheBust: true,
    filter: (el) => {
      if (!(el instanceof HTMLElement)) return true
      // Skip the approval dock itself so it is not in the shot.
      if (el.dataset?.appCaptureDock === '1') return false
      return true
    },
  })
  return toRawB64(dataUrl)
}
