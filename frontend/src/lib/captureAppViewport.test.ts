import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { buildCaptureJpegOptions } from './captureAppViewport.ts'

describe('buildCaptureJpegOptions', () => {
  it('does not set width/height (those reflow and crush the right pane)', () => {
    const opts = buildCaptureJpegOptions({
      clientWidth: 1600,
      clientHeight: 900,
      innerWidth: 1600,
      innerHeight: 900,
      devicePixelRatio: 2,
    })
    assert.equal('width' in opts, false)
    assert.equal('height' in opts, false)
  })

  it('downscales wide windows via canvasWidth/canvasHeight only', () => {
    const opts = buildCaptureJpegOptions({
      clientWidth: 1600,
      clientHeight: 900,
      innerWidth: 1600,
      innerHeight: 900,
      devicePixelRatio: 1,
      maxWidth: 1280,
    })
    assert.equal(opts.canvasWidth, 1280)
    assert.equal(opts.canvasHeight, 720)
    assert.equal(opts.pixelRatio, 1)
  })

  it('leaves windows at or under maxWidth at native canvas size', () => {
    const opts = buildCaptureJpegOptions({
      clientWidth: 1280,
      clientHeight: 800,
      innerWidth: 1280,
      innerHeight: 800,
      devicePixelRatio: 2,
    })
    assert.equal(opts.canvasWidth, undefined)
    assert.equal(opts.canvasHeight, undefined)
    assert.equal(opts.pixelRatio, 2)
  })

  it('caps pixelRatio at 2', () => {
    const opts = buildCaptureJpegOptions({
      clientWidth: 1000,
      clientHeight: 800,
      innerWidth: 1000,
      innerHeight: 800,
      devicePixelRatio: 3,
    })
    assert.equal(opts.pixelRatio, 2)
  })
})
