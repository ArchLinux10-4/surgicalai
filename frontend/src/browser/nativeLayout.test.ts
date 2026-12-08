import assert from 'node:assert/strict'
import test from 'node:test'
import { nextPhase, occludedByRects, rectsIntersect, samplePoints } from './nativeLayout.ts'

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