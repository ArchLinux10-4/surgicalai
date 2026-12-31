import assert from 'node:assert/strict'
import test from 'node:test'
import { fitViewport, nextPhase, occludedByRects, rectsIntersect, samplePoints } from './nativeLayout.ts'

test('samplePoints covers the rect', () => {
  const pts = samplePoints({ x: 0, y: 0, width: 100, height: 100 }, 50)
  assert.ok(pts.length >= 4)
})

test('rectsIntersect detects overlap', () => {
  assert.equal(rectsIntersect({ x: 0, y: 0, width: 10, height: 10 }, { x: 5, y: 5, width: 10, height: 10 }), true)
  assert.equal(rectsIntersect({ x: 0, y: 0, width: 10, height: 10 }, { x: 20, y: 0, width: 10, height: 10 }), false)
})

test('occludedByRects ignores zero-size occluders', () => {
  const host = { x: 0, y: 0, width: 1440, height: 900 }
  const zeroAtCorner = { x: 1420, y: 880, width: 0, height: 0 }
  assert.equal(occludedByRects(host, [zeroAtCorner]), false)
  const real = { x: 1420, y: 880, width: 20, height: 20 }
  assert.equal(occludedByRects(host, [real]), true)
})

test('nextPhase state machine', () => {
  assert.equal(nextPhase('covered', false), 'live')
  assert.equal(nextPhase('live', true), 'covering')
  assert.equal(nextPhase('covering', true), 'stay')
  assert.equal(nextPhase('live', false), 'stay')
})

test('fitViewport fills the panel for Responsive or an unmeasured panel', () => {
  const host = { x: 10, y: 20, width: 700, height: 500 }
  const full = { ...host, device: null }
  assert.deepEqual(fitViewport(host, { w: 0, h: 0 }), full)
  assert.deepEqual(fitViewport(host, undefined), full)
  const empty = { x: 10, y: 20, width: 0, height: 0 }
  assert.deepEqual(fitViewport(empty, { w: 390, h: 844 }), { ...empty, device: null })
})

test('fitViewport centers a size that fits, at 100%', () => {
  assert.deepEqual(fitViewport({ x: 100, y: 50, width: 600, height: 900 }, { w: 390, h: 844 }), {
    x: 205, y: 78, width: 390, height: 844, device: null,
  })
})

test('fitViewport scales a too-wide size by width', () => {
  assert.deepEqual(fitViewport({ x: 0, y: 0, width: 640, height: 600 }, { w: 1280, h: 800 }), {
    x: 0, y: 100, width: 640, height: 400, device: { width: 1280, height: 800, scale: 0.5 },
  })
})

test('fitViewport scales a too-tall size by height', () => {
  assert.deepEqual(fitViewport({ x: 0, y: 0, width: 900, height: 590 }, { w: 820, h: 1180 }), {
    x: 245, y: 0, width: 410, height: 590, device: { width: 820, height: 1180, scale: 0.5 },
  })
})
