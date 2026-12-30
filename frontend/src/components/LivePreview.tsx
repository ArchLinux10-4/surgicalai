import React, { useState, useCallback, useEffect, useRef, Component } from 'react'
import { useOffline } from '../lib/useOffline'
import { SandpackProvider, SandpackPreview, useSandpack } from '@codesandbox/sandpack-react'
import { useThemeStore } from '../stores/themeStore'
import { Fullscreen, FullscreenExit, Refresh } from '@mui/icons-material'
import { api } from '../api/client'
import { clientLog } from '../lib/clientLog'
import { ProjectPreviewBar } from './ProjectPreviewBar'
import { shouldOfferProjectPreview } from '../lib/projectPreview'
import { useIsMobileViewport } from '../lib/useIsMobileViewport'
import { useAppStore } from '../stores/appStore'

/* ─── Public API ───────────────────────────────────────────────── */
export function isVisualFile(filename: string): boolean {
  return /\.(tsx|jsx|html|htm)$/i.test(filename)
}

interface LivePreviewProps {
  code: string
  filename: string
  modifiedCode?: string
  /** Other proposed files, by filename, to render with this one. */
  overrides?: Record<string, string>
  sessionId?: string
  fileId?: string
}

/* The resolved import graph returned by the backend preview-bundle endpoint. */
interface PreviewBundle {
  entry: string
  entryImport: string
  files: Record<string, string>
  dependencies: Record<string, string>
  external: string[]
  unresolved: string[]
  component: string
}

/* ─── Error boundary — shows compile errors instead of a blank screen ── */
interface EBState { error: string | null }
class PreviewErrorBoundary extends Component<
  { children: React.ReactNode; onError?: (msg: string) => void },
  EBState
> {
  state: EBState = { error: null }
  static getDerivedStateFromError(e: Error): EBState {
    return { error: e.message || String(e) }
  }
  componentDidCatch(e: Error) {
    this.props.onError?.(e.message || String(e))
  }
  reset() { this.setState({ error: null }) }
  render() {
    if (this.state.error) {
      return (
        <div className="h-full flex flex-col items-start justify-start p-4 bg-red-950/30 overflow-auto">
          <div className="text-[11px] font-semibold text-red-400 mb-2">⚠ Preview error</div>
          <pre className="text-[11px] text-red-300/80 whitespace-pre-wrap font-mono leading-relaxed">
            {this.state.error}
          </pre>
        </div>
      )
    }
    return this.props.children
  }
}

function SandpackErrorBridge({ onError }: { onError: (msg: string | null) => void }) {
  const { sandpack } = useSandpack()
  const message = sandpack.error?.message
    || (sandpack.status === 'timeout' ? 'The preview bundler timed out.' : '')
  useEffect(() => {
    onError(message || null)
  }, [message, onError])
  return null
}

/* ─── Fallback helpers (used only when no session graph is available) ───── */
function detectComponent(code: string): string {
  return (
    code.match(/export\s+default\s+(?:function|class)\s+([A-Z]\w*)/)?.[1] ||
    code.match(/export\s+default\s+([A-Z]\w*)/)?.[1] ||
    code.match(/export\s+(?:function|class)\s+([A-Z][a-z]\w*)/)?.[1] ||
    [...code.matchAll(/(?:function|const)\s+([A-Z][a-z][a-zA-Z0-9]*)\s*[=(]/g)].pop()?.[1] ||
    'App'
  )
}

function prepareCode(raw: string): string {
  let code = raw
  code = code.replace(
    /^import\s+type\s+.+?from\s+['"][^'"]+['"]\s*;?\s*$/gm,
    '// [type import removed for preview]'
  )
  code = code.replace(
    /^import\s+['"]([^'"]+)['"]\s*;?\s*$/gm,
    (_, path) => `// [side-effect import removed: ${path}]`
  )
  code = code.replace(
    /^import\s+(.+?)\s+from\s+['"](@\/[^'"]+)['"]\s*;?\s*$/gm,
    (_, spec, path) => buildStub(spec, `@/ alias: ${path}`)
  )
  code = code.replace(
    /^import\s+(.+?)\s+from\s+['"](\.{1,2}[^'"]+)['"]\s*;?\s*$/gm,
    (_, spec, path) => buildStub(spec, path)
  )
  if (/import\.meta\.env/.test(code)) {
    const envStub = `const __import_meta_env__ = typeof import.meta !== 'undefined' && import.meta.env ? import.meta.env : {};\n`
    code = envStub + code.replace(/import\.meta\.env/g, '__import_meta_env__')
  }
  return code
}

function buildStub(spec: string, pathComment: string): string {
  const names = spec
    .replace(/\*\s+as\s+(\w+)/, '$1')
    .replace(/[{}]/g, '')
    .split(',')
    .map((s: string) => s.trim().split(/\s+as\s+/).pop()?.trim())
    .filter((n): n is string => !!n && /^\w+$/.test(n))

  if (!names.length) return `// [no names to stub from: ${pathComment}]`

  return names.map((n) =>
    `const ${n}: any = (() => { ` +
    `const DATA=/^(user|loading|isLoading|error|data|status|count|list|items|token|id|name|email|value|config|options|state|type|mode|size|length|theme|session|message|result|response|success|ready|open|visible|active|enabled|disabled|selected|checked|collapsed|expanded|setupRequired|isAuthenticated|isAdmin|isDark|isLight|isOpen|isMobile|isDesktop)$/;` +
    `const mk=(t)=>new Proxy(function(){},{` +
    `get:(_,k)=>{if(typeof k==='symbol')return undefined;if(k==='__esModule')return undefined;` +
    `if(k==='then'){if(!t)return undefined;return function(r){try{r&&r({data:{}});}catch(e){}return mk(true);};}` +
    `if(DATA.test(String(k)))return undefined;return mk(true);},` +
    `apply:()=>mk(true),construct:()=>({})});return mk(false); })(); ` +
    `// stubbed from: ${pathComment}`
  ).join('\n')
}

/* Base files always present in the Sandpack workspace. */
const BASE_INDEX_CSS = [
  '*, *::before, *::after { box-sizing: border-box; }',
  'html, body { margin: 0; padding: 0; width: 100%; height: 100%; background: transparent; }',
  '#root { width: 100%; height: 100%; }',
].join(' ')

const BASE_DEPS: Record<string, string> = {
  'lucide-react': 'latest',
  'class-variance-authority': 'latest',
  'clsx': 'latest',
  'tailwind-merge': 'latest',
}

/* ─── Component ────────────────────────────────────────────────── */
/** A preview loads packages and styles from the web. Offline, ask first. */
export function LivePreview(props: LivePreviewProps) {
  const offline = useOffline()
  const [allowed, setAllowed] = useState(false)
  if (offline && !allowed) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2 text-xs text-muted">
        <span>This preview uses the internet.</span>
        <button type="button" onClick={() => setAllowed(true)} className="rounded border border-border px-2 py-1 text-ink hover:bg-overlay">
          Load preview
        </button>
      </div>
    )
  }
  return <LivePreviewFrame {...props} />
}

function LivePreviewFrame({ code, filename, modifiedCode, overrides, sessionId, fileId }: LivePreviewProps) {
  const { theme } = useThemeStore()
  const [expanded, setExpanded] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)
  const [sandpackError, setSandpackError] = useState<string | null>(null)
  const [bundlerError, setBundlerError] = useState<string | null>(null)
  const loggedPreviewError = useRef('')
  const [bundle, setBundle] = useState<PreviewBundle | null>(null)
  const [bundleLoading, setBundleLoading] = useState(false)
  const [htmlPreviewPath, setHtmlPreviewPath] = useState<string | null>(null)
  const [htmlPreviewLoading, setHtmlPreviewLoading] = useState(false)
  const [htmlUseSrcDoc, setHtmlUseSrcDoc] = useState(false)

  const handleRefresh = useCallback(() => {
    setSandpackError(null)
    setBundlerError(null)
    setRefreshKey((k) => k + 1)
  }, [])

  const src = modifiedCode ?? code
  const isHtml = /\.html?$/i.test(filename)
  const hosted = useAppStore(s => !!s.settings?.is_hosted)
  const repoPath = useAppStore(s => (fileId ? s.sessionFiles.find(f => f.id === fileId)?.repo_path : '') || '')
  const mobile = useIsMobileViewport()
  const previewIsUnsaved = modifiedCode !== undefined && modifiedCode !== code
  const offerPreview = shouldOfferProjectPreview({
    hosted, mobile, isHtml, sessionId, fileId, repoPath,
  })

  // The preview crash used to stay in component state, so we could not tell
  // how often a rendered edit actually broke. This event is the base rate.
  useEffect(() => {
    if (!sandpackError) {
      loggedPreviewError.current = ''
      return
    }
    if (loggedPreviewError.current === sandpackError) return
    loggedPreviewError.current = sandpackError
    clientLog('preview_runtime_error', {
      filename,
      message: sandpackError.slice(0, 300),
      bundled: Boolean(bundle),
    }, sessionId)
  }, [sandpackError, filename, sessionId, bundle])
  const apiBase = (import.meta as any).env?.VITE_API_URL || ''

  useEffect(() => {
    if (!isHtml || !sessionId || !fileId) {
      setHtmlPreviewPath(null)
      setHtmlUseSrcDoc(false)
      return
    }
    let cancelled = false
    setHtmlPreviewLoading(true)
    setHtmlUseSrcDoc(false)
    api.sessionFiles
      .previewUrl(sessionId, fileId)
      .then((r) => {
        if (!cancelled) setHtmlPreviewPath(r.url)
      })
      .catch(() => {
        if (!cancelled) {
          setHtmlPreviewPath(null)
          setHtmlUseSrcDoc(true)
        }
      })
      .finally(() => {
        if (!cancelled) setHtmlPreviewLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [isHtml, sessionId, fileId, refreshKey])

  /* ── Resolve the full import graph from the session (components + CSS + deps) ── */
  useEffect(() => {
    if (isHtml || !sessionId || !fileId) {
      setBundle(null)
      return
    }
    let cancelled = false
    setBundleLoading(true)
    api.sessionFiles
      .previewBundle(sessionId, fileId, src, overrides)
      .then((b: PreviewBundle) => {
        if (!cancelled) setBundle(b && b.files ? b : null)
      })
      .catch(() => {
        if (!cancelled) setBundle(null) // graceful fall back to single-file mode
      })
      .finally(() => {
        if (!cancelled) setBundleLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [isHtml, sessionId, fileId, src, refreshKey, JSON.stringify(overrides)])

  const previewStyle: React.CSSProperties = expanded
    ? { flex: 1, minHeight: 0, width: '100%' }
    : { height: '440px', width: '100%' }

  const containerCls = `flex flex-col rounded-lg border border-border overflow-hidden${
    expanded ? ' fixed inset-4 z-50 bg-base' : ''
  }`

  const resolvedCount = bundle ? Object.keys(bundle.files).length : 0
  const unresolvedCount = bundle ? bundle.unresolved.length : 0

  const toolbar = (
    <div className="flex items-center justify-between px-3 py-1.5 bg-surface border-b border-border flex-shrink-0">
      <div className="flex items-center gap-2 min-w-0">
        <span className="text-[11px] text-muted font-mono truncate">👁 {filename}</span>
        {resolvedCount > 1 && (
          <span
            className="text-[10px] text-accent/80 bg-accent/10 px-1.5 py-0.5 rounded flex-shrink-0"
            title="Local files (components + CSS) resolved into this preview"
          >
            {resolvedCount} files
          </span>
        )}
        {unresolvedCount > 0 && (
          <span
            className="text-[10px] text-amber-500 bg-amber-500/10 px-1.5 py-0.5 rounded flex-shrink-0"
            title={`Imports not found in this session (stubbed): ${bundle?.unresolved.join(', ')}`}
          >
            {unresolvedCount} stubbed
          </span>
        )}
        {sandpackError && (
          <span className="text-[10px] text-red-400 bg-red-500/10 px-1.5 py-0.5 rounded flex-shrink-0">
            ⚠ error
          </span>
        )}
        {bundlerError && (
          <span className="text-[10px] text-red-400 bg-red-500/10 px-1.5 py-0.5 rounded flex-shrink-0" title={bundlerError}>
            build error
          </span>
        )}
      </div>
      <div className="flex gap-1">
        <button
          onClick={handleRefresh}
          className="p-1 rounded hover:bg-hover text-muted hover:text-fg"
          title="Reload preview"
        >
          <Refresh sx={{ fontSize: 11 }} />
        </button>
        <button
          onClick={() => setExpanded((e) => !e)}
          className="p-1 rounded hover:bg-hover text-muted hover:text-fg"
          title={expanded ? 'Collapse' : 'Expand'}
        >
          {expanded ? <FullscreenExit sx={{ fontSize: 11 }} /> : <Fullscreen sx={{ fontSize: 11 }} />}
        </button>
      </div>
    </div>
  )

  const previewBar = offerPreview ? (
    <ProjectPreviewBar
      sessionId={sessionId}
      fileId={fileId}
      emphasized={unresolvedCount > 0 || !!sandpackError || !!bundlerError}
      previewIsUnsaved={previewIsUnsaved}
    />
  ) : null

  /* ── Option A: HTML via signed backend URL or srcdoc ───────────── */
  if (isHtml) {
    const signedSrc =
      htmlPreviewPath && !htmlUseSrcDoc
        ? `${apiBase.replace(/\/$/, '')}${htmlPreviewPath}`
        : null

    return (
      <div className={containerCls}>
        {toolbar}
        <div style={previewStyle}>
          {htmlPreviewLoading && sessionId && fileId && !htmlUseSrcDoc ? (
            <div className="flex items-center justify-center h-full bg-base">
              <span className="text-[11px] text-muted animate-pulse">Loading preview…</span>
            </div>
          ) : signedSrc ? (
            <iframe
              key={`${refreshKey}-url`}
              src={signedSrc}
              sandbox="allow-scripts allow-same-origin"
              style={{ width: '100%', height: '100%', border: 'none', background: 'transparent', display: 'block' }}
              title={`Preview: ${filename}`}
            />
          ) : (
            <iframe
              key={`${refreshKey}-doc`}
              sandbox="allow-scripts"
              srcDoc={src}
              style={{ width: '100%', height: '100%', border: 'none', background: 'transparent', display: 'block' }}
              title={`Preview: ${filename}`}
            />
          )}
        </div>
      </div>
    )
  }

  /* ── While the graph is resolving, hold the frame (avoids a flash of the
        single-file fallback that then remounts as the full bundle). ── */
  if (sessionId && fileId && bundleLoading && !bundle) {
    return (
      <div className={containerCls}>
        {toolbar}
        {previewBar}
        <div style={previewStyle} className="flex items-center justify-center bg-base">
          <span className="text-[11px] text-muted animate-pulse">Resolving imports…</span>
        </div>
      </div>
    )
  }

  /* ── Option B: TSX/JSX via Sandpack ──────────────────────────── */
  let sandpackFiles: Record<string, string>
  let sandpackDeps: Record<string, string>

  if (bundle && bundle.files) {
    // Full module graph: real components + CSS + declared npm deps.
    const harness = [
      "import React from 'react';",
      "import { createRoot } from 'react-dom/client';",
      "import './index.css';",
      `import App from '${bundle.entryImport}';`,
      "createRoot(document.getElementById('root')!).render(<App />);",
    ].join('\n')
    sandpackFiles = {
      ...bundle.files,
      '/index.css': BASE_INDEX_CSS,
      '/index.tsx': harness,
    }
    sandpackDeps = { ...BASE_DEPS, ...(bundle.dependencies || {}) }
  } else {
    // Fallback: single-file stub mode (no session context available).
    const componentName = detectComponent(src)
    const hasDefault = /export\s+default\s+/.test(src)
    const processedCode = prepareCode(src)
    const appCode = hasDefault ? processedCode : `${processedCode}\nexport default ${componentName}`
    sandpackFiles = {
      '/App.tsx': appCode,
      '/index.css': BASE_INDEX_CSS,
      '/index.tsx': [
        "import React from 'react';",
        "import { createRoot } from 'react-dom/client';",
        "import './index.css';",
        "import App from './App';",
        "createRoot(document.getElementById('root')!).render(<App />);",
      ].join('\n'),
    }
    sandpackDeps = BASE_DEPS
  }

  // Re-mount Sandpack whenever the file set or refresh key changes.
  const sandpackKey = `${refreshKey}-${bundle ? 'graph' : 'single'}-${Object.keys(sandpackFiles).length}-${src.length}`

  return (
    <div className={containerCls}>
      {toolbar}
      {previewBar}
      <div style={previewStyle}>
        <PreviewErrorBoundary onError={setSandpackError}>
          <SandpackProvider
            key={sandpackKey}
            template="react-ts"
            style={{ height: '100%', width: '100%' }}
            files={sandpackFiles}
            theme={theme === 'dark' ? 'dark' : 'light'}
            customSetup={{ dependencies: sandpackDeps }}
            options={{
              // Load Tailwind synchronously before first paint so utility
              // classes are present on the initial render, not a frame late.
              externalResources: ['https://cdn.tailwindcss.com/3.4.1'],
            }}
          >
            <SandpackErrorBridge onError={setBundlerError} />
            <SandpackPreview
              style={{ height: '100%', width: '100%' }}
              showOpenInCodeSandbox={false}
              showRefreshButton={false}
            />
          </SandpackProvider>
        </PreviewErrorBoundary>
      </div>
    </div>
  )
}
