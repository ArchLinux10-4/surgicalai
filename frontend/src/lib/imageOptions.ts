import {
  DEFAULT_IMAGE_MODEL,
  qualitiesFor,
  supportsComplexity,
} from './imageCapabilities.ts'
import { computeMatchSize } from './imageSize.ts'

export interface ImageOptions {
  imageModel: string
  quality: string
  size: string
  outputFormat: string
  background: 'auto' | 'transparent' | 'opaque'
  compression: number
  action: 'auto' | 'generate' | 'edit'
  complexity: 'auto' | 'low' | 'medium' | 'high'
  moderation: 'auto' | 'low'
}

export const DEFAULT_IMAGE_OPTIONS: ImageOptions = {
  imageModel: DEFAULT_IMAGE_MODEL,
  quality: 'auto',
  size: 'auto',
  outputFormat: 'png',
  background: 'auto',
  compression: 100,
  action: 'auto',
  complexity: 'auto',
  moderation: 'auto',
}

export function patchOptions(prev: ImageOptions, patch: Partial<ImageOptions>): ImageOptions {
  const next: ImageOptions = { ...prev, ...patch }
  if ('imageModel' in patch) {
    if (!qualitiesFor(next.imageModel).includes(next.quality)) {
      next.quality = 'high'
    }
    if (!supportsComplexity(next.imageModel)) {
      next.complexity = 'auto'
    }
  }
  if (next.background === 'transparent' && next.outputFormat === 'jpeg') {
    if ('outputFormat' in patch && !('background' in patch)) {
      return prev
    }
    next.outputFormat = 'png'
  }
  next.compression = Math.max(0, Math.min(100, Math.round(Number(next.compression) || 0)))
  return next
}

export interface ImageGenerateInputImage {
  base64: string
  mime: string
  width?: number
  height?: number
}

export interface BuildGenerateBodyContext {
  prompt: string
  model: string
  images: ImageGenerateInputImage[]
  hasSession: boolean
  previousResponseId?: string
  roleHint?: string
}

export interface ImageGenerateBody {
  prompt: string
  model?: string
  images?: { base64: string; mime: string }[]
  quality?: string
  size?: string
  output_format?: string
  previous_response_id?: string
  image_model?: string
  background?: string
  output_compression?: number
  action?: string
  complexity?: string
  moderation?: string
  role_hint?: string
}

export function buildGenerateBody(
  opts: ImageOptions,
  ctx: BuildGenerateBodyContext,
): ImageGenerateBody {
  const resolvedSize =
    opts.size === 'match'
      ? computeMatchSize(ctx.images[0]?.width, ctx.images[0]?.height) ?? undefined
      : opts.size !== 'auto'
        ? opts.size
        : undefined

  const body: ImageGenerateBody = {
    prompt: ctx.prompt.trim(),
  }

  if (ctx.model) {
    body.model = ctx.model
  }
  if (!ctx.hasSession && ctx.images.length > 0) {
    body.images = ctx.images.map(img => ({ base64: img.base64, mime: img.mime }))
  }
  if (!ctx.hasSession && ctx.roleHint) {
    body.role_hint = ctx.roleHint
  }
  if (opts.quality !== 'auto') {
    body.quality = opts.quality
  }
  if (resolvedSize) {
    body.size = resolvedSize
  }
  if (opts.outputFormat !== 'png') {
    body.output_format = opts.outputFormat
  }
  if (ctx.hasSession && ctx.previousResponseId) {
    body.previous_response_id = ctx.previousResponseId
  }
  if (opts.imageModel !== DEFAULT_IMAGE_MODEL) {
    body.image_model = opts.imageModel
  }
  if (opts.background !== 'auto') {
    body.background = opts.background
  }
  if (
    (opts.outputFormat === 'jpeg' || opts.outputFormat === 'webp') &&
    opts.compression !== 100
  ) {
    body.output_compression = opts.compression
  }
  if (opts.action !== 'auto') {
    body.action = opts.action
  }
  if (supportsComplexity(opts.imageModel) && opts.complexity !== 'auto') {
    body.complexity = opts.complexity
  }
  if (opts.moderation !== 'auto') {
    body.moderation = opts.moderation
  }

  return body
}