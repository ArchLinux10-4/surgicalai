import React, { type ReactNode } from 'react'
import {
  IMAGE_MODELS,
  qualitiesFor,
  supportsComplexity,
  SIZE_GROUPS,
  isExperimentalSize,
} from '../lib/imageCapabilities'
import type { ImageOptions } from '../lib/imageOptions'

const qualityLabel: Record<string, string> = {
  auto: 'Auto (model decides)',
  low: 'Low — fastest, cheapest',
  medium: 'Medium',
  high: 'High — best, priciest',
  xhigh: 'XHigh (slow, costs more)',
  max: 'Max (slowest, costs most)',
}

const FORMAT_OPTIONS = [
  { value: 'png', label: 'PNG (lossless)' },
  { value: 'jpeg', label: 'JPEG (faster)' },
  { value: 'webp', label: 'WebP (smaller)' },
] as const

export interface ImageOptionsPanelProps {
  opts: ImageOptions
  onChange: (patch: Partial<ImageOptions>) => void
  busy: boolean
  hasSession: boolean
  hasImages: boolean
  variant: 'sidebar' | 'compact'
  matchPreview?: string | null
  leading?: ReactNode
  trailing?: ReactNode
}

function FieldSelect({
  label,
  className,
  value,
  disabled,
  title,
  onChange,
  children,
}: {
  label?: string
  className: string
  value: string
  disabled: boolean
  title?: string
  onChange: (v: string) => void
  children: React.ReactNode
}) {
  const select = (
    <select
      value={value}
      disabled={disabled}
      title={title}
      onChange={e => onChange(e.target.value)}
      className={className}
    >
      {children}
    </select>
  )
  if (!label) return select
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-xs font-medium text-muted uppercase tracking-wide">{label}</label>
      {select}
    </div>
  )
}

function AdvancedBlock({
  opts,
  onChange,
  busy,
  hasSession,
  hasImages,
  classSelect,
}: {
  opts: ImageOptions
  onChange: (patch: Partial<ImageOptions>) => void
  busy: boolean
  hasSession: boolean
  hasImages: boolean
  classSelect: string
}) {
  const showCompression = opts.outputFormat === 'jpeg' || opts.outputFormat === 'webp'
  return (
    <details className="group">
      <summary className="text-xs font-medium text-muted uppercase tracking-wide cursor-pointer select-none">
        Advanced
      </summary>
      <div className="mt-3 flex flex-col gap-3">
        <FieldSelect
          label="Background"
          className={classSelect}
          value={opts.background}
          disabled={busy}
          onChange={v => onChange({ background: v as ImageOptions['background'] })}
        >
          <option value="auto">Auto</option>
          <option value="transparent">Transparent</option>
          <option value="opaque">Opaque</option>
        </FieldSelect>
        {showCompression && (
          <div className="flex flex-col gap-1.5">
            <label className="text-xs font-medium text-muted uppercase tracking-wide">
              Compression ({opts.compression}%)
            </label>
            <input
              type="range"
              min={0}
              max={100}
              value={opts.compression}
              disabled={busy}
              onChange={e => onChange({ compression: Number(e.target.value) })}
              className="w-full"
            />
          </div>
        )}
        <FieldSelect
          label="Action"
          className={classSelect}
          value={opts.action}
          disabled={busy}
          onChange={v => onChange({ action: v as ImageOptions['action'] })}
        >
          <option value="auto">Auto</option>
          <option value="generate">Generate only</option>
          <option value="edit" disabled={!hasImages && !hasSession}>
            Edit only
          </option>
        </FieldSelect>
        {supportsComplexity(opts.imageModel) && (
          <FieldSelect
            label="Complexity"
            className={classSelect}
            value={opts.complexity}
            disabled={busy}
            onChange={v => onChange({ complexity: v as ImageOptions['complexity'] })}
          >
            <option value="auto">Auto</option>
            <option value="low">Low</option>
            <option value="medium">Medium</option>
            <option value="high">High</option>
          </FieldSelect>
        )}
        <FieldSelect
          label="Moderation"
          className={classSelect}
          value={opts.moderation}
          disabled={busy}
          onChange={v => onChange({ moderation: v as ImageOptions['moderation'] })}
        >
          <option value="auto">Auto</option>
          <option value="low">Low (more permissive)</option>
        </FieldSelect>
      </div>
    </details>
  )
}

export function ImageOptionsPanel({
  opts,
  onChange,
  busy,
  hasSession,
  hasImages,
  variant,
  matchPreview,
  leading,
  trailing,
}: ImageOptionsPanelProps) {
  const sidebarSelect =
    'w-full rounded-lg border border-border bg-base px-3 py-2 text-sm disabled:opacity-50 focus:outline-none focus:border-accent/60'
  const compactSelect =
    'rounded-lg border border-border bg-base px-2 py-2 text-xs disabled:opacity-50 focus:outline-none focus:border-accent/60'

  const classSelect = variant === 'sidebar' ? sidebarSelect : compactSelect

  const imageModelSelect = (
    <FieldSelect
      label={variant === 'sidebar' ? 'Image model' : undefined}
      className={classSelect}
      value={opts.imageModel}
      disabled={busy || hasSession}
      title={hasSession ? 'Locked for this session. Start a new session to change.' : 'Image model'}
      onChange={v => onChange({ imageModel: v })}
    >
      {IMAGE_MODELS.map(m => (
        <option key={m.id} value={m.id}>{m.label}</option>
      ))}
    </FieldSelect>
  )

  const qualitySelect = (
    <FieldSelect
      label={variant === 'sidebar' ? 'Quality' : undefined}
      className={classSelect}
      value={opts.quality}
      disabled={busy}
      title={variant === 'compact' ? 'Quality' : undefined}
      onChange={v => onChange({ quality: v })}
    >
      {qualitiesFor(opts.imageModel).map(q => (
        <option key={q} value={q}>
          {variant === 'compact'
            ? (q === 'auto' ? 'Auto' : q.charAt(0).toUpperCase() + q.slice(1))
            : (qualityLabel[q] ?? q)}
        </option>
      ))}
    </FieldSelect>
  )

  const sizeSelect = (
    <select
      value={opts.size}
      onChange={e => onChange({ size: e.target.value })}
      disabled={busy}
      title={variant === 'compact' ? 'Size' : undefined}
      className={classSelect}
    >
      {SIZE_GROUPS.map(g => (
        <optgroup key={g.label} label={g.label}>
          {g.options.map(o => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </optgroup>
      ))}
    </select>
  )

  const formatSelect = (
    <select
      value={opts.outputFormat}
      onChange={e => onChange({ outputFormat: e.target.value })}
      disabled={busy}
      title={variant === 'compact' ? 'Output format' : undefined}
      className={classSelect}
    >
      {FORMAT_OPTIONS.map(o => (
        <option
          key={o.value}
          value={o.value}
          disabled={o.value === 'jpeg' && opts.background === 'transparent'}
        >
          {o.label}
        </option>
      ))}
    </select>
  )

  const hints = (
    <>
      {isExperimentalSize(opts.size) && (
        <p className="text-[11px] text-muted">Large sizes are experimental and can be slow.</p>
      )}
      {opts.background === 'transparent' && opts.imageModel === 'gpt-image-2' && (
        <p className="text-[11px] text-muted">Transparent background is a preview on GPT Image 2.</p>
      )}
    </>
  )

  if (variant === 'compact') {
    return (
      <>
        <div className="flex items-center gap-2 flex-wrap">
          {leading}
          {imageModelSelect}
          {qualitySelect}
          {sizeSelect}
          {formatSelect}
          {trailing}
        </div>
        {hints}
        <AdvancedBlock
          opts={opts}
          onChange={onChange}
          busy={busy}
          hasSession={hasSession}
          hasImages={hasImages}
          classSelect={sidebarSelect}
        />
      </>
    )
  }

  return (
    <div className="flex flex-col gap-4">
      {imageModelSelect}
      {qualitySelect}
      <div className="flex gap-2">
        <div className="flex flex-col gap-1.5 flex-1">
          <label className="text-xs font-medium text-muted uppercase tracking-wide">Size</label>
          {sizeSelect}
          {opts.size === 'match' && (
            <p className="text-[11px] text-muted">
              {!hasImages
                ? 'Upload an image to use Match.'
                : matchPreview
                  ? `Output: ${matchPreview}${hasImages ? '' : ''}.`
                  : 'Dimensions unknown — output size falls back to Auto.'}
            </p>
          )}
        </div>
        <div className="flex flex-col gap-1.5 flex-1">
          <label className="text-xs font-medium text-muted uppercase tracking-wide">Format</label>
          {formatSelect}
        </div>
      </div>
      {hints}
      <AdvancedBlock
        opts={opts}
        onChange={onChange}
        busy={busy}
        hasSession={hasSession}
        hasImages={hasImages}
        classSelect={sidebarSelect}
      />
    </div>
  )
}