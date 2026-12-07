import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  qualitiesFor,
  supportsComplexity,
  isExperimentalSize,
  IMAGE_MODELS,
  SIZE_GROUPS,
} from './imageCapabilities.ts'
import { isValidImageSize } from './imageSize.ts'

describe('imageCapabilities', () => {
  it('lists all backend image models', () => {
    assert.deepEqual(IMAGE_MODELS.map(m => m.id), [
      'gpt-image-2',
      'gpt-image-2.6-flare',
      'gpt-image-2.6-sunburst',
      'gpt-image-2.5-flare',
      'gpt-image-2.5-sunburst',
    ])
  })

  it('validates size group presets', () => {
    for (const g of SIZE_GROUPS) {
      for (const o of g.options) {
        if (o.value === 'auto' || o.value === 'match') continue
        const [w, h] = o.value.split('x').map(Number)
        assert.ok(isValidImageSize(w, h), o.value)
      }
    }
  })

  it('flags experimental 4K sizes only', () => {
    assert.equal(isExperimentalSize('3840x2160'), true)
    assert.equal(isExperimentalSize('2160x3840'), true)
    assert.equal(isExperimentalSize('2048x2048'), false)
    assert.equal(isExperimentalSize('1024x1024'), false)
  })

  it('returns qualities per model with fallback', () => {
    assert.equal(qualitiesFor('gpt-image-2').includes('xhigh'), false)
    assert.equal(qualitiesFor('gpt-image-2.6-flare').includes('xhigh'), true)
    assert.deepEqual(qualitiesFor('unknown-model'), qualitiesFor('gpt-image-2'))
  })

  it('complexity only on 2.6 models', () => {
    assert.equal(supportsComplexity('gpt-image-2'), false)
    assert.equal(supportsComplexity('gpt-image-2.6-flare'), true)
    assert.equal(supportsComplexity('gpt-image-2.5-flare'), false)
  })
})