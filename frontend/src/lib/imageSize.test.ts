import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { computeMatchSize, isValidImageSize } from './imageSize.ts'

function parseSize(s: string): [number, number] {
  const [w, h] = s.split('x').map(Number)
  return [w, h]
}

describe('computeMatchSize', () => {
  it('square 800x800 yields 1024x1024', () => {
    assert.equal(computeMatchSize(800, 800), '1024x1024')
  })

  it('portrait 1200x1800 yields valid 2:3 size', () => {
    const s = computeMatchSize(1200, 1800)
    assert.ok(s)
    const [w, h] = parseSize(s!)
    assert.ok(isValidImageSize(w, h))
    assert.ok(Math.abs(w / h - 2 / 3) < 0.02)
  })

  it('landscape 4000x3000 yields valid 4:3 under 2K pixel budget', () => {
    const s = computeMatchSize(4000, 3000)
    assert.ok(s)
    const [w, h] = parseSize(s!)
    assert.ok(isValidImageSize(w, h))
    assert.ok(w * h <= 2048 * 2048)
    assert.ok(Math.abs(w / h - 4 / 3) < 0.02)
  })

  it('panorama 6000x1000 clamps extreme ratio', () => {
    const s = computeMatchSize(6000, 1000)
    assert.ok(s)
    const [w, h] = parseSize(s!)
    assert.ok(isValidImageSize(w, h))
    assert.ok(Math.max(w, h) / Math.min(w, h) <= 3)
  })

  it('returns null for missing or zero dimensions', () => {
    assert.equal(computeMatchSize(undefined, 100), null)
    assert.equal(computeMatchSize(100, undefined), null)
    assert.equal(computeMatchSize(0, 100), null)
    assert.equal(computeMatchSize(100, 0), null)
  })

  it('every output passes isValidImageSize', () => {
    for (const [w, h] of [
      [800, 800],
      [1200, 1800],
      [4000, 3000],
      [6000, 1000],
      [1920, 1080],
    ] as const) {
      const s = computeMatchSize(w, h)
      if (s) {
        const [W, H] = parseSize(s)
        assert.ok(isValidImageSize(W, H), `${w}x${h} -> ${s}`)
      }
    }
  })
})

describe('isValidImageSize', () => {
  it('accepts presets and 1280x1920', () => {
    for (const [w, h] of [
      [1024, 1024],
      [1536, 1024],
      [1024, 1536],
      [2048, 2048],
      [1280, 1920],
    ]) {
      assert.ok(isValidImageSize(w, h), `${w}x${h}`)
    }
  })

  it('rejects invalid dimensions', () => {
    assert.equal(isValidImageSize(1000, 1000), false)
    assert.equal(isValidImageSize(4000, 2160), false)
    assert.equal(isValidImageSize(4096, 1024), false)
    assert.equal(isValidImageSize(512, 512), false)
  })
})