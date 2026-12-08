import assert from 'node:assert/strict'
import test from 'node:test'
import {
  cleanUserAgent,
  isAllowedUrl,
  nextBackoff,
  nextPhase,
  rectsIntersect,
  shouldShowFirstTab,
  splashPage,
  toViewBounds,
} from '../src/pure.mjs'

test('splashPage uses utf-8 and the system font', () => {
  const html = splashPage('Starting SurgicalAI', 'Line one\n<script>', { busy: true })
  assert.match(html, /charset="utf-8"/)
  assert.match(html, /-apple-system/)
  assert.match(html, /Starting SurgicalAI/)
  const logo = html.match(/<img class="mark" src="data:image\/svg\+xml;base64,([^"]+)"[^>]*alt="Surgical AI"/)[1]
  assert.match(Buffer.from(logo, 'base64').toString(), /viewBox="0 0 770 227"/)
  assert.match(html, /&lt;script&gt;/)
  assert.match(html, /class="spin"/)
  assert.doesNotMatch(html, /\u2026/)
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

test('shouldShowFirstTab and rectsIntersect', () => {
  assert.equal(shouldShowFirstTab(true, 0), true)
  assert.equal(shouldShowFirstTab(true, 1), false)
  assert.equal(rectsIntersect({ x: 0, y: 0, width: 10, height: 10 }, { x: 5, y: 5, width: 10, height: 10 }), true)
})

test('nextPhase', () => {
  assert.equal(nextPhase('covered', false), 'live')
  assert.equal(nextPhase('live', true), 'covering')
})