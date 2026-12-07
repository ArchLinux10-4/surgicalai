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

export function latestMacRelease(releases, current) {
  const list = Array.isArray(releases) ? releases : []
  let best = null
  let bestVer = current
  for (const rel of list) {
    if (rel.draft || rel.prerelease) continue
    const tag = String(rel.tag_name || '')
    const m = tag.match(/^mac-v(\d+\.\d+\.\d+)$/)
    if (!m) continue
    const version = m[1]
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