import assert from 'node:assert/strict'
import test from 'node:test'
import { captureCssWidth } from '../src/pure.mjs'

test('css_width wins and is rounded', () => {
  assert.equal(captureCssWidth({ css_width: 640.4, css_scale: true }, { width: 800 }), 640)
})

test('css_scale uses the view width', () => {
  assert.equal(captureCssWidth({ css_scale: true }, { width: 799.6 }), 800)
})

test('a rect crop is never rescaled by css_scale', () => {
  assert.equal(captureCssWidth({ css_scale: true, rect: { x: 0, y: 0, width: 10, height: 10 } }, { width: 800 }), undefined)
})

test('no hints means no resize', () => {
  assert.equal(captureCssWidth({}, { width: 800 }), undefined)
  assert.equal(captureCssWidth(undefined, undefined), undefined)
  assert.equal(captureCssWidth({ css_scale: true }, { width: 0 }), undefined)
  assert.equal(captureCssWidth({ css_width: -5 }, { width: 800 }), undefined)
})