import { useEffect, useId, useRef, useState } from 'react'
import { blockRemoteLoads } from '../lib/offlineMode'
import { useOffline } from '../lib/useOffline'
import ContentCopy from '@mui/icons-material/ContentCopy'
import Check from '@mui/icons-material/Check'
import OpenInFull from '@mui/icons-material/OpenInFull'
import { useThemeStore } from '../stores/themeStore'
import { CodeBlock } from './CodeBlock'

const svgCache = new Map<string, string>()
let renderChain: Promise<void> = Promise.resolve()
let mermaidMod: typeof import('mermaid') | null = null
let initTheme = ''

function cssRgb(varName: string): string {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(varName).trim()
  if (!raw) return ''
  return `rgb(${raw.replace(/\s+/g, ', ')})`
}

function themeVariables() {
  const base = cssRgb('--c-base') || '#0d1117'
  const surface = cssRgb('--c-surface') || '#161b22'
  const ink = cssRgb('--c-ink') || '#e6edf3'
  const border = cssRgb('--c-border') || '#30363d'
  const accent = cssRgb('--c-accent') || '#58a6ff'
  return {
    background: base,
    mainBkg: surface,
    primaryColor: accent,
    primaryTextColor: ink,
    primaryBorderColor: border,
    lineColor: border,
    textColor: ink,
    nodeBorder: border,
    clusterBkg: surface,
    titleColor: ink,
    edgeLabelBackground: surface,
  }
}

async function getMermaid(theme: string) {
  if (!mermaidMod) {
    mermaidMod = await import('mermaid')
  }
  if (initTheme !== theme) {
    mermaidMod.default.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: 'base',
      themeVariables: themeVariables(),
    })
    initTheme = theme
  }
  return mermaidMod.default
}

function hashCode(s: string): string {
  let h = 0
  for (let i = 0; i < s.length; i++) {
    h = (Math.imul(31, h) + s.charCodeAt(i)) | 0
  }
  return String(h)
}

function queueRender<T>(fn: () => Promise<T>): Promise<T> {
  const run = renderChain.then(fn) as Promise<T>
  renderChain = run.then(() => undefined, () => undefined)
  return run
}

export function MermaidDiagram({ code }: { code: string }) {
  const theme = useThemeStore((s) => s.theme)
  const offline = useOffline()
  const rawId = useId().replace(/:/g, '')
  const hostRef = useRef<HTMLDivElement>(null)
  const [error, setError] = useState<string | null>(null)
  const [showSource, setShowSource] = useState(false)
  const [copied, setCopied] = useState(false)
  const [expanded, setExpanded] = useState(false)

  const source = (code || '').trim()

  useEffect(() => {
    if (!source || showSource) return
    let cancelled = false
    const drawn = offline ? blockRemoteLoads(source) : source
    const cacheKey = `${theme}:${hashCode(drawn)}`

    const run = async () => {
      const cached = svgCache.get(cacheKey)
      if (cached && hostRef.current) {
        hostRef.current.innerHTML = cached
        setError(null)
        return
      }
      await queueRender(async () => {
        if (cancelled) return
        const mermaid = await getMermaid(theme)
        const id = `mmd-${rawId}-${hashCode(drawn)}`
        const { svg } = await mermaid.render(id, drawn)
        if (cancelled || !hostRef.current) return
        hostRef.current.innerHTML = svg
        svgCache.set(cacheKey, svg)
        setError(null)
      }).catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Diagram could not be drawn.')
        }
      })
    }

    void run()
    return () => {
      cancelled = true
    }
  }, [source, theme, rawId, showSource, offline])

  const handleCopy = () => {
    void navigator.clipboard.writeText(source)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  if (!source) return null

  if (error) {
    return (
      <div className="my-3">
        <p className="text-[12px] text-danger mb-2">Diagram could not be drawn.</p>
        <CodeBlock code={source} language="mermaid" />
      </div>
    )
  }

  return (
    <div className="my-3 rounded-xl overflow-hidden border border-border/60 bg-base shadow-lg">
      <div className="flex items-center justify-between px-3.5 py-2 bg-surface/80 border-b border-border/60">
        <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded border text-accent bg-accent/10 border-accent/20">
          Diagram
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setShowSource((v) => !v)}
            className="px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60"
          >
            {showSource ? 'Show diagram' : 'Show source'}
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60"
          >
            {copied ? <Check sx={{ fontSize: 12 }} className="text-green-400" /> : <ContentCopy sx={{ fontSize: 12 }} />}
            <span>{copied ? 'Copied' : 'Copy'}</span>
          </button>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60"
          >
            <OpenInFull sx={{ fontSize: 12 }} />
            <span>{expanded ? 'Fit' : 'Expand'}</span>
          </button>
        </div>
      </div>
      {showSource ? (
        <CodeBlock code={source} language="mermaid" />
      ) : (
        <div
          className={`overflow-x-auto p-4 ${expanded ? 'min-h-[24rem]' : 'max-h-[28rem]'}`}
          ref={hostRef}
          aria-label="Mermaid diagram"
        />
      )}
    </div>
  )
}

export function MermaidPendingPlaceholder() {
  return (
    <div className="my-3 rounded-lg border border-border/50 bg-surface/40 px-3 py-2.5 text-[13px] text-muted">
      Drawing diagram…
    </div>
  )
}