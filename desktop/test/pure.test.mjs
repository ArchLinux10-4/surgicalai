import assert from 'node:assert/strict'
import test from 'node:test'
import { Script } from 'node:vm'
import {
  buildTabsPayload,
  clampBounds,
  cleanUserAgent,
  cookieRemovalUrl,
  cookiesForHost,
  hardRefreshScope,
  isAllowedUrl,
  isGoogleAuthHost,
  normalizeRect,
  nextBackoff,
  nextPhase,
  partitionNameForUser,
  pickExpression,
  rectsIntersect,
  resolveMicAccess,
  shouldAllowAuthPopup,
  shouldShowFirstTab,
  splashPage,
  toViewBounds,
  userAgentForUrl,
} from '../src/pure.mjs'
import { INTRO_MIN_HOLD_MS, INTRO_MS, introLayers } from '../src/splashIntro.mjs'

test('splashPage uses utf-8 and the system font', () => {
  const html = splashPage('Could not start', 'Line one\n<script>')
  assert.match(html, /charset="utf-8"/)
  assert.match(html, /-apple-system/)
  assert.match(html, /Could not start/)
  const logo = html.match(/<img class="mark" src="data:image\/svg\+xml;base64,([^"]+)"[^>]*alt="Surgical AI"/)[1]
  assert.match(Buffer.from(logo, 'base64').toString(), /viewBox="0 0 770 227"/)
  assert.match(html, /&lt;script&gt;/)
  assert.doesNotMatch(html, /class="spin"/)
  assert.doesNotMatch(html, /<canvas/)
  assert.doesNotMatch(html, /\u2026/)
})

test('busy splashPage plays the startup intro and keeps the status text', () => {
  const html = splashPage('Starting SurgicalAI', 'Version 1.\n<b>x</b>', { busy: true })
  assert.match(html, /charset="utf-8"/)
  assert.match(html, /<canvas id="intro"/)
  assert.match(html, /Starting SurgicalAI/)
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/)
  assert.match(html, /class="spin"/)
  assert.match(html, /prefers-reduced-motion/)
  assert.doesNotMatch(html, /<b>x<\/b>/)
  assert.doesNotMatch(html, /\u2026/)
  const script = html.match(/<script>([\s\S]*?)<\/script>/)
  assert.ok(script)
  assert.doesNotThrow(() => new Script(script[1]))
})

test('intro runs for 3.5 seconds and is built from the shipped logo', () => {
  assert.equal(INTRO_MS, 3500)
  assert.equal(INTRO_MIN_HOLD_MS, 3700)
  const layers = introLayers()
  assert.equal(layers.length, 10)
  assert.match(layers[0], /^<path /)
  assert.match(layers[9], /^<g /)
})

test('toViewBounds scales by zoom', () => {
  assert.deepEqual(toViewBounds({ x: 10, y: 20, width: 100, height: 50 }, 2), {
    x: 20, y: 40, width: 200, height: 100,
  })
})

test('isAllowedUrl allows http(s) and about:blank', () => {
  assert.equal(isAllowedUrl('https://example.com'), true)
  assert.equal(isAllowedUrl('file:///tmp'), false)
  assert.equal(isAllowedUrl('javascript:alert(1)'), false)
  assert.equal(isAllowedUrl('chrome://version'), false)
})

test('nextBackoff grows capped', () => {
  assert.equal(nextBackoff(500), 750)
  assert.equal(nextBackoff(4000), 5000)
})

test('cleanUserAgent strips Electron and app name', () => {
  const ua = 'Mozilla/5.0 (Macintosh) surgicalai-desktop/0.1.0 Chrome/146 Electron/45.6.1 Safari/537.36'
  const out = cleanUserAgent(ua, 'surgicalai-desktop')
  assert.match(out, /Chrome/)
  assert.doesNotMatch(out, /Electron/)
  assert.doesNotMatch(out, /surgicalai-desktop/)
})

test('isGoogleAuthHost only matches measured Google sign-in hosts', () => {
  assert.equal(isGoogleAuthHost('https://accounts.google.com/signin'), true)
  assert.equal(isGoogleAuthHost('https://accounts.youtube.com/?hl=en'), true)
  assert.equal(isGoogleAuthHost('https://www.google.com/'), false)
  assert.equal(isGoogleAuthHost('https://evil.com/accounts.google.com'), false)
  assert.equal(isGoogleAuthHost(''), false)
})

test('shouldAllowAuthPopup requires allowed URL and Google auth host', () => {
  assert.equal(shouldAllowAuthPopup('https://accounts.google.com/gsi/select'), true)
  assert.equal(shouldAllowAuthPopup('https://example.com'), false)
  assert.equal(shouldAllowAuthPopup('javascript:alert(1)'), false)
})

test('partitionNameForUser builds persist partition or rejects unsafe ids', () => {
  assert.equal(
    partitionNameForUser('a1b2c3d4-e5f6-7890-abcd-ef1234567890'),
    'persist:surgical-browser-a1b2c3d4-e5f6-7890-abcd-ef1234567890',
  )
  assert.equal(partitionNameForUser(''), null)
  assert.equal(partitionNameForUser('../etc'), null)
  assert.equal(partitionNameForUser('a/b'), null)
})

test('userAgentForUrl picks native on Google auth hosts only', () => {
  const native = 'Mozilla/5.0 Electron/45.6.1'
  const cleaned = 'Mozilla/5.0'
  assert.equal(userAgentForUrl('https://accounts.google.com/', native, cleaned), native)
  assert.equal(userAgentForUrl('https://example.com/', native, cleaned), cleaned)
})

test('shouldShowFirstTab and rectsIntersect', () => {
  assert.equal(shouldShowFirstTab(true, 0), true)
  assert.equal(shouldShowFirstTab(true, 1), false)
  assert.equal(rectsIntersect({ x: 0, y: 0, width: 10, height: 10 }, { x: 5, y: 5, width: 10, height: 10 }), true)
})

test('nextPhase', () => {
  assert.equal(nextPhase('covered', false), 'live')
  assert.equal(nextPhase('live', true), 'covering')
})

test('pickExpression arms __surgicalSetPick', () => {
  const on = pickExpression(true)
  assert.match(on, /__surgicalSetPick\(true\)/)
  assert.doesNotMatch(on, /__surgicalPickState/)
})

test('clampBounds', () => {
  assert.deepEqual(clampBounds({ x: 1.2, y: 2.7, width: 10.1, height: 0.4 }), {
    x: 1, y: 3, width: 10, height: 1,
  })
  assert.equal(clampBounds({ x: NaN, y: 0, width: 1, height: 1 }), null)
  assert.equal(clampBounds({ x: 0, y: 0, width: Infinity, height: 1 }), null)
})

test('normalizeRect', () => {
  assert.deepEqual(normalizeRect({ x: -2, y: 5, width: 10, height: 8 }, 1), {
    x: 0, y: 4, width: 9, height: 10,
  })
  assert.equal(normalizeRect({ x: 0, y: 0, width: 0, height: 0 }), undefined)
})

test('resolveMicAccess non-mac is granted', () => {
  assert.equal(resolveMicAccess('linux', 'denied', false), 'granted')
})

test('resolveMicAccess prompts on mac not-determined', () => {
  assert.equal(resolveMicAccess('darwin', 'not-determined', true), 'granted')
  assert.equal(resolveMicAccess('darwin', 'not-determined', false), 'denied')
  assert.equal(resolveMicAccess('darwin', 'restricted', undefined), 'restricted')
  assert.equal(resolveMicAccess('darwin', 'denied', undefined), 'denied')
})

test('buildTabsPayload', () => {
  const tabs = [{
    url: 'https://x', title: 'T', faviconData: 'data:image/png;base64,abc',
    loading: false, canGoBack: true, canGoForward: false,
  }]
  const payload = buildTabsPayload(tabs, 0)
  assert.equal(payload[0].favicon, 'data:image/png;base64,abc')
  assert.equal(payload[0].display_url, 'https://x')
  assert.equal(payload[0].can_go_back, true)
  assert.equal(payload[0].active, true)
})

test('hardRefreshScope covers only the current http(s) site', () => {
  assert.deepEqual(hardRefreshScope('https://app.example.com/a?b=1'), { origin: 'https://app.example.com', host: 'app.example.com' })
  assert.deepEqual(hardRefreshScope('http://127.0.0.1:5199/x'), { origin: 'http://127.0.0.1:5199', host: '127.0.0.1' })
  assert.equal(hardRefreshScope('about:blank'), null)
  assert.equal(hardRefreshScope('data:text/html,hi'), null)
  assert.equal(hardRefreshScope(''), null)
  assert.equal(hardRefreshScope('not a url'), null)
})

test('cookiesForHost matches host-only and domain cookies, never look-alikes or other sites', () => {
  const jar = [
    { name: 'domain', domain: '.example.com' },
    { name: 'host', domain: 'app.example.com' },
    { name: 'apex_only', domain: 'example.com' },
    { name: 'other_site', domain: 'other.example.org' },
    { name: 'lookalike', domain: 'notexample.com' },
    { name: 'lookalike_dot', domain: '.evil-example.com' },
    { name: 'sibling', domain: 'www.example.com' },
  ]
  assert.deepEqual(cookiesForHost(jar, 'app.example.com').map((c) => c.name), ['domain', 'host'])
  assert.deepEqual(cookiesForHost(jar, 'example.com').map((c) => c.name), ['domain', 'apex_only'])
  assert.deepEqual(cookiesForHost(jar, '').map((c) => c.name), [])
  assert.deepEqual(cookiesForHost(null, 'example.com'), [])
})

test('cookieRemovalUrl rebuilds the URL a cookie lives at', () => {
  assert.equal(cookieRemovalUrl({ domain: '.example.com', path: '/', secure: true }), 'https://example.com/')
  assert.equal(cookieRemovalUrl({ domain: '127.0.0.1', path: '/admin', secure: false }), 'http://127.0.0.1/admin')
  assert.equal(cookieRemovalUrl({ domain: 'a.com' }), 'http://a.com/')
})
