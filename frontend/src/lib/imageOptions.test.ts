import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_IMAGE_OPTIONS,
  buildGenerateBody,
  patchOptions,
} from './imageOptions.ts'

const baseCtx = {
  prompt: 'hello',
  model: 'gpt-5.5',
  images: [] as { base64: string; mime: string; width?: number; height?: number }[],
  hasSession: false,
}

describe('patchOptions', () => {
  it('forces PNG when transparent and JPEG selected together', () => {
    const next = patchOptions(DEFAULT_IMAGE_OPTIONS, {
      background: 'transparent',
      outputFormat: 'jpeg',
    })
    assert.equal(next.outputFormat, 'png')
  })

  it('rejects JPEG while background is transparent', () => {
    const transparent = {
      ...DEFAULT_IMAGE_OPTIONS,
      background: 'transparent' as const,
      outputFormat: 'png',
    }
    const next = patchOptions(transparent, { outputFormat: 'jpeg' })
    assert.equal(next, transparent)
  })

  it('resets quality when switching to gpt-image-2 from xhigh', () => {
    const withXhigh = {
      ...DEFAULT_IMAGE_OPTIONS,
      imageModel: 'gpt-image-2.6-flare',
      quality: 'xhigh',
    }
    const next = patchOptions(withXhigh, { imageModel: 'gpt-image-2' })
    assert.equal(next.quality, 'high')
  })

  it('resets complexity when switching off 2.6', () => {
    const withCx = {
      ...DEFAULT_IMAGE_OPTIONS,
      imageModel: 'gpt-image-2.6-flare',
      complexity: 'low' as const,
    }
    const next = patchOptions(withCx, { imageModel: 'gpt-image-2' })
    assert.equal(next.complexity, 'auto')
  })
})

describe('buildGenerateBody', () => {
  it('matches today default JSON keys', () => {
    const body = JSON.parse(JSON.stringify(buildGenerateBody(DEFAULT_IMAGE_OPTIONS, baseCtx)))
    assert.deepEqual(body, { prompt: 'hello', model: 'gpt-5.5' })
  })

  it('sends image_model when not default', () => {
    const body = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, imageModel: 'gpt-image-2.6-flare' },
      baseCtx,
    )
    assert.equal(body.image_model, 'gpt-image-2.6-flare')
  })

  it('omits compression for png and at 100', () => {
    const png = buildGenerateBody(DEFAULT_IMAGE_OPTIONS, baseCtx)
    assert.equal(png.output_compression, undefined)
    const full = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, outputFormat: 'jpeg', compression: 100 },
      baseCtx,
    )
    assert.equal(full.output_compression, undefined)
  })

  it('sends compression for webp under 100', () => {
    const body = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, outputFormat: 'webp', compression: 40 },
      baseCtx,
    )
    assert.equal(body.output_compression, 40)
  })

  it('resolves match size when dimensions exist', () => {
    const body = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, size: 'match' },
      {
        ...baseCtx,
        images: [{ base64: 'x', mime: 'image/png', width: 1920, height: 1080 }],
      },
    )
    assert.match(body.size ?? '', /^\d+x\d+$/)
  })

  it('omits size for match without dimensions', () => {
    const body = buildGenerateBody({ ...DEFAULT_IMAGE_OPTIONS, size: 'match' }, baseCtx)
    assert.equal(body.size, undefined)
  })

  it('chains session without images', () => {
    const body = buildGenerateBody(DEFAULT_IMAGE_OPTIONS, {
      ...baseCtx,
      hasSession: true,
      previousResponseId: 'resp_abc',
    })
    assert.equal(body.previous_response_id, 'resp_abc')
    assert.equal(body.images, undefined)
  })

  it('sends role_hint only on first turn when provided', () => {
    const body = buildGenerateBody(DEFAULT_IMAGE_OPTIONS, {
      ...baseCtx,
      images: [{ base64: 'x', mime: 'image/png' }, { base64: 'y', mime: 'image/png' }],
      roleHint: 'Edit Image 1.',
    })
    assert.equal(body.role_hint, 'Edit Image 1.')
    const chained = buildGenerateBody(DEFAULT_IMAGE_OPTIONS, {
      ...baseCtx,
      hasSession: true,
      roleHint: 'Edit Image 1.',
    })
    assert.equal(chained.role_hint, undefined)
  })

  it('match size uses first image in ordered list', () => {
    const body = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, size: 'match' },
      {
        ...baseCtx,
        images: [
          { base64: 'b', mime: 'image/png', width: 100, height: 100 },
          { base64: 'a', mime: 'image/png', width: 1920, height: 1080 },
        ],
      },
    )
    const onlyFirst = buildGenerateBody(
      { ...DEFAULT_IMAGE_OPTIONS, size: 'match' },
      {
        ...baseCtx,
        images: [{ base64: 'b', mime: 'image/png', width: 100, height: 100 }],
      },
    )
    assert.equal(body.size, onlyFirst.size)
  })
})