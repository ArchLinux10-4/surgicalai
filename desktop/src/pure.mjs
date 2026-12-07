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