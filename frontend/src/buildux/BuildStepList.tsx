import { useEffect, useRef } from 'react'
import type { BuildStep } from './types.ts'

function glyph(status: BuildStep['status']): { mark: string; className: string } {
  if (status === 'done') return { mark: '✓', className: 'text-success' }
  if (status === 'running') return { mark: '•', className: 'text-accent' }
  if (status === 'blocked') return { mark: '!', className: 'text-danger' }
  if (status === 'skipped') return { mark: '–', className: 'text-muted' }
  return { mark: '○', className: 'text-muted' }
}

export function BuildStepList({ steps, current }: { steps: BuildStep[]; current: number }) {
  const root = useRef<HTMLDivElement>(null)
  useEffect(() => {
    root.current?.querySelector('[data-current="true"]')?.scrollIntoView({ block: 'nearest' })
  }, [current, steps])
  return (
    <div ref={root} className="max-h-[40vh] overflow-y-auto border-t border-border/60 py-1" role="list">
      {steps.map((step, index) => {
        const icon = glyph(step.status)
        const active = index + 1 === current
        return (
          <div
            key={step.id}
            role="listitem"
            data-current={active ? 'true' : 'false'}
            className={`flex min-h-[44px] items-center gap-2 px-3 text-[12px] ${active ? 'bg-accent/10' : ''}`}
          >
            <span className={`w-4 shrink-0 text-center ${icon.className}`} aria-hidden>{icon.mark}</span>
            <span className="min-w-0 flex-1 text-ink" title={step.reason || undefined}>
              <span className="block truncate">{step.label}</span>
              {step.reason ? <span className="block truncate text-[10px] text-muted">{step.reason}</span> : null}
            </span>
            {step.filename ? (
              <span className="max-w-[40%] shrink-0 truncate rounded border border-border px-1.5 py-0.5 font-mono text-[10px] text-muted" title={step.filename}>
                {step.filename.split(/[/\\]/).pop()}
              </span>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}
