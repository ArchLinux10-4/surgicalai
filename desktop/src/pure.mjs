import { readFileSync } from 'node:fs'
import { introMarkup, introScript } from './splashIntro.mjs'

const splashLogo = `data:image/svg+xml;base64,${readFileSync(new URL('./surgical-ai-logo.svg', import.meta.url)).toString('base64')}`

export function toViewBounds(rect, zoom) {
  const z = zoom || 1
  return {
    x: Math.round(rect.x * z),
    y: Math.round(rect.y * z),
    width: Math.round(rect.width * z),
    height: Math.round(rect.height * z),
  }
}

export function isAllowedUrl(url) {
  if (!url || url === 'about:blank') return true
  try {
    const u = new URL(url)
    if (u.protocol === 'javascript:' || u.protocol === 'file:' || u.protocol === 'chrome:') {
      return false
    }
    return u.protocol === 'http:' || u.protocol === 'https:' || u.protocol === 'about:'
  } catch {
    return false
  }
}

export function cleanUserAgent(ua, appName = '') {
  let out = String(ua || '').replace(/\s*Electron\/\S+/g, ' ')
  if (appName) {
    const escaped = appName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    out = out.replace(new RegExp(`\\s*${escaped}\\/\\S+`, 'g'), ' ')
  }
  return out.replace(/\s+/g, ' ').trim()
}

/** Exact hosts from Orca/opencode measurements — do not invent others. */
export function isGoogleAuthHost(url) {
  try {
    const host = new URL(String(url || '')).hostname
    return host === 'accounts.google.com' || host === 'accounts.youtube.com'
  } catch {
    return false
  }
}

export function shouldAllowAuthPopup(url) {
  return isAllowedUrl(url) && isGoogleAuthHost(url)
}

/** Persistent Electron partition for one SurgicalAI user. Null if id is unsafe. */
export function partitionNameForUser(userId) {
  const id = String(userId ?? '').trim()
  if (!id || !/^[a-zA-Z0-9_-]+$/.test(id)) return null
  return `persist:surgical-browser-${id}`
}

export function userAgentForUrl(url, nativeUa, cleanedUa) {
  return isGoogleAuthHost(url) ? nativeUa : cleanedUa
}

export function nextBackoff(ms) {
  return Math.min(5000, Math.max(500, (ms || 500) * 1.5))
}

export function rectsIntersect(a, b) {
  return !(
    a.x + a.width <= b.x
    || b.x + b.width <= a.x
    || a.y + a.height <= b.y
    || b.y + b.height <= a.y
  )
}

export function shouldShowFirstTab(visible, tabCount) {
  return visible && tabCount === 0
}

export function nextPhase(phase, cover) {
  if (phase === 'live' && cover) return 'covering'
  if (phase === 'covered' && !cover) return 'live'
  return 'stay'
}

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** Startup splash with the intro animation; the status text appears once it ends. */
function introSplashPage(title, body) {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SurgicalAI</title>
<style>
  html, body { height: 100%; margin: 0; overflow: hidden; background: #0d1117; color: #e6edf3; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
  #intro { position: fixed; inset: 0; width: 100vw; height: 100vh; object-fit: contain; }
  #status {
    position: fixed; left: 0; right: 0; top: calc(50% + 150px * var(--s, 1));
    text-align: center; padding: 0 24px; opacity: 0; transition: opacity 0.4s ease;
  }
  #status.on { opacity: 1; }
  #status h1 { margin: 0 0 6px; font-size: 18px; font-weight: 650; letter-spacing: -0.02em; }
  #status p { margin: 0; color: #8b949e; font-size: 13px; line-height: 1.5; white-space: pre-wrap; }
  .spin {
    width: 20px; height: 20px; margin: 18px auto 0;
    border: 2px solid #30363d; border-top-color: #58a6ff; border-radius: 50%;
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  ${introMarkup()}
  <div id="status" role="status">
    <h1>${escapeHtml(title)}</h1>
    <p>${escapeHtml(body)}</p>
    <div class="spin" role="progressbar" aria-label="Loading"></div>
  </div>
  <noscript><style>#status { opacity: 1; }</style></noscript>
  <script>${introScript()}</script>
</body>
</html>`
}

export function splashPage(title, body, { busy = false } = {}) {
  if (busy) return introSplashPage(title, body)
  const spinner = busy
    ? '<div class="spin" role="progressbar" aria-label="Loading"></div>'
    : ''
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SurgicalAI</title>
<style>
  html, body { height: 100%; margin: 0; background: #0d1117; color: #e6edf3; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
  .wrap { min-height: 100%; display: flex; align-items: center; justify-content: center; }
  .card { text-align: center; max-width: 440px; padding: 32px 28px; }
  .mark { display: block; width: 280px; max-width: 100%; height: auto; margin: 0 auto 22px; }
  h1 { margin: 0 0 8px; font-size: 22px; font-weight: 650; letter-spacing: -0.02em; }
  p { margin: 0; color: #8b949e; font-size: 14px; line-height: 1.5; white-space: pre-wrap; }
  .spin {
    width: 22px; height: 22px; margin: 22px auto 0;
    border: 2px solid #30363d; border-top-color: #58a6ff; border-radius: 50%;
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="wrap"><div class="card">
    <img class="mark" src="${splashLogo}" width="770" height="227" alt="Surgical AI">
    <h1>${escapeHtml(title)}</h1>
    <p>${escapeHtml(body)}</p>
    ${spinner}
  </div></div>
</body>
</html>`
}

export function compareVersions(a, b) {
  const pa = String(a || '0.0.0').replace(/^mac-v/i, '').split('.').map((n) => Number(n) || 0)
  const pb = String(b || '0.0.0').replace(/^mac-v/i, '').split('.').map((n) => Number(n) || 0)
  for (let i = 0; i < 3; i++) {
    const da = pa[i] || 0
    const db = pb[i] || 0
    if (da > db) return 1
    if (da < db) return -1
  }
  return 0
}

export const pickExpression = (on) =>
  `window.__surgicalSetPick ? (window.__surgicalSetPick(${on ? 'true' : 'false'}), true) : false`

export function clampBounds(rect) {
  if (!rect) return null
  const [x, y, w, h] = ['x', 'y', 'width', 'height'].map((k) => Number(rect[k]))
  if (![x, y, w, h].every(Number.isFinite)) return null
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.max(1, Math.round(w)),
    height: Math.max(1, Math.round(h)),
  }
}

export function normalizeRect(rect, pad = 0) {
  if (!rect) return undefined
  const [x, y, w, h] = ['x', 'y', 'width', 'height'].map((k) => Number(rect[k]))
  if (![x, y, w, h].every(Number.isFinite)) return undefined
  const x0 = Math.max(0, Math.floor(x - pad))
  const y0 = Math.max(0, Math.floor(y - pad))
  const x1 = Math.ceil(x + w + pad)
  const y1 = Math.ceil(y + h + pad)
  if (x1 - x0 < 1 || y1 - y0 < 1) return undefined
  return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 }
}

// A Browser tab size that is bigger than the panel: the page keeps width x height and is drawn
// at `scale`. null means no override (Responsive, or a size that already fits).
export function deviceParams(raw) {
  const [width, height, scale] = ['width', 'height', 'scale'].map((k) => Number(raw?.[k]))
  const side = (n) => Number.isInteger(n) && n >= 1 && n <= 10000
  if (!side(width) || !side(height) || !(scale > 0 && scale < 1)) return null
  return { width, height, scale }
}

/** Parameters for CDP Emulation.setDeviceMetricsOverride, which survives navigations. */
export function emulationParams(device) {
  return { ...device, deviceScaleFactor: 0, mobile: false }
}

/** Page coordinates to on-screen view coordinates. */
export function scaleRect(rect, scale) {
  if (!rect) return undefined
  return {
    x: Math.round(rect.x * scale),
    y: Math.round(rect.y * scale),
    width: Math.max(1, Math.round(rect.width * scale)),
    height: Math.max(1, Math.round(rect.height * scale)),
  }
}

// Width, in CSS pixels, to scale a capture to. An explicit css_width wins. css_scale means
// "the view's own CSS width" and only applies to whole-view captures (a rect crop keeps its size).
export function captureCssWidth(args, bounds) {
  const explicit = Number(args?.css_width)
  if (Number.isFinite(explicit) && explicit > 0) return Math.round(explicit)
  if (args?.css_scale && !args?.rect) {
    const w = Number(bounds?.width)
    if (Number.isFinite(w) && w > 0) return Math.round(w)
  }
  return undefined
}

/** A hard refresh clears the current site only (never the whole browser profile). */
export function hardRefreshScope(url) {
  try {
    const u = new URL(String(url || ''))
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null
    return { origin: u.origin, host: u.hostname }
  } catch {
    return null
  }
}

/** Cookies a page on `host` can see: host-only cookies and domain cookies, on any path or port. */
export function cookiesForHost(cookies, host) {
  const h = String(host || '').toLowerCase()
  if (!h) return []
  return (Array.isArray(cookies) ? cookies : []).filter((c) => {
    const domain = String(c?.domain || '').toLowerCase().replace(/^\./, '')
    if (!domain) return false
    return h === domain || (c.domain.startsWith('.') && h.endsWith(`.${domain}`))
  })
}

/** The URL Electron's cookies.remove needs to find this exact cookie. */
export function cookieRemovalUrl(cookie) {
  const domain = String(cookie?.domain || '').replace(/^\./, '')
  return `${cookie?.secure ? 'https' : 'http'}://${domain}${cookie?.path || '/'}`
}

export function buildTabsPayload(tabs, active) {
  return tabs.map((t, i) => ({
    index: i,
    url: t.url,
    display_url: t.url,
    title: t.title || '',
    favicon: t.faviconData || '',
    loading: !!t.loading,
    can_go_back: !!t.canGoBack,
    can_go_forward: !!t.canGoForward,
    active: i === active,
  }))
}

export function latestMacRelease(releases, current, { skipVersions = [] } = {}) {
  const list = Array.isArray(releases) ? releases : []
  const skip = new Set((skipVersions || []).map(String))
  let best = null
  let bestVer = current
  for (const rel of list) {
    if (rel.draft || rel.prerelease) continue
    const tag = String(rel.tag_name || '')
    const m = tag.match(/^mac-v(\d+\.\d+\.\d+)$/)
    if (!m) continue
    const version = m[1]
    if (skip.has(version)) continue
    if (compareVersions(version, current) <= 0) continue
    if (compareVersions(version, bestVer) <= 0) continue
    const assets = rel.assets || []
    const dmg = assets.find((a) => String(a.name || '').endsWith('-arm64.dmg'))
    best = {
      version,
      url: dmg?.browser_download_url || null,
      notes: String(rel.body || '').trim(),
      page: rel.html_url || null,
    }
    bestVer = version
  }
  return best
}

/** macOS TCC microphone status after optional askForMediaAccess. */
export function resolveMicAccess(platform, status, askedGranted) {
  if (platform !== 'darwin') return 'granted'
  if (status === 'not-determined') {
    return askedGranted ? 'granted' : 'denied'
  }
  if (status === 'granted') return 'granted'
  if (status === 'restricted') return 'restricted'
  return 'denied'
}