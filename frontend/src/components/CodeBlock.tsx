import React, { useState } from 'react'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { vscDarkPlus } from 'react-syntax-highlighter/dist/esm/styles/prism'
import { oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism'
import { useThemeStore } from '../stores/themeStore'
import { MermaidDiagram, MermaidPendingPlaceholder } from './MermaidDiagram'
import { PENDING_LANG } from '../lib/mermaidFence'
import { markdownCodeKind } from '../lib/markdownCodeKind'
import { saveBlob } from '../lib/saveBlob'
import { Check, ContentCopy, FileDownload, KeyboardArrowDown, KeyboardArrowUp } from '@mui/icons-material';
import { openBrowserTo } from '../browser/openBrowser'
import { proposalPathUrl } from '../lib/proposalPreview'
import { useAppStore } from '../stores/appStore'
import { useProposalPreviewStore } from '../stores/proposalPreviewStore'

const COLLAPSE_LINES = 8

const LANG_LABELS: Record<string, string> = {
  python: 'Python', py: 'Python',
  typescript: 'TypeScript', ts: 'TypeScript',
  tsx: 'TSX', jsx: 'JSX',
  javascript: 'JavaScript', js: 'JavaScript',
  go: 'Go', rust: 'Rust', java: 'Java',
  cpp: 'C++', c: 'C', cs: 'C#',
  bash: 'Bash', sh: 'Shell', zsh: 'Shell',
  sql: 'SQL', json: 'JSON', yaml: 'YAML', yml: 'YAML',
  html: 'HTML', css: 'CSS', scss: 'SCSS',
  markdown: 'Markdown', md: 'Markdown',
  dockerfile: 'Dockerfile', toml: 'TOML',
  ruby: 'Ruby', rb: 'Ruby', php: 'PHP',
  kotlin: 'Kotlin', swift: 'Swift',
}

const LANG_COLORS: Record<string, string> = {
  python: 'text-blue-400 bg-blue-400/10 border-blue-400/20',
  typescript: 'text-cyan-400 bg-cyan-400/10 border-cyan-400/20',
  tsx: 'text-cyan-300 bg-cyan-300/10 border-cyan-300/20',
  jsx: 'text-yellow-300 bg-yellow-300/10 border-yellow-300/20',
  javascript: 'text-yellow-400 bg-yellow-400/10 border-yellow-400/20',
  go: 'text-teal-400 bg-teal-400/10 border-teal-400/20',
  rust: 'text-orange-400 bg-orange-400/10 border-orange-400/20',
  bash: 'text-green-400 bg-green-400/10 border-green-400/20',
  sh: 'text-green-400 bg-green-400/10 border-green-400/20',
  sql: 'text-purple-400 bg-purple-400/10 border-purple-400/20',
  json: 'text-muted bg-muted/10 border-muted/20',
}

interface CodeBlockProps {
  code: string
  language?: string
  filename?: string
}

export function CodeBlock({ code, language = 'text', filename }: CodeBlockProps) {
  const [copied, setCopied] = useState(false)
  const [collapsed, setCollapsed] = useState(true)
  const theme = useThemeStore(s => s.theme)

  const lines = code.split('\n')
  const isLong = lines.length > COLLAPSE_LINES
  const displayCode = isLong && collapsed ? lines.slice(0, COLLAPSE_LINES).join('\n') : code

  const lang = language.toLowerCase().replace(/^language-/, '')
  const label = LANG_LABELS[lang] || lang.toUpperCase() || 'CODE'
  const colorClass = LANG_COLORS[lang] || 'text-muted bg-muted/10 border-muted/20'

  const handleCopy = () => {
    navigator.clipboard.writeText(code)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const handleDownload = () => {
    const ext = lang === 'python' || lang === 'py' ? 'py'
      : lang === 'typescript' || lang === 'ts' ? 'ts'
      : lang === 'tsx' ? 'tsx'
      : lang === 'javascript' || lang === 'js' ? 'js'
      : lang === 'go' ? 'go'
      : lang === 'rust' ? 'rs'
      : lang === 'bash' || lang === 'sh' ? 'sh'
      : lang === 'sql' ? 'sql'
      : lang === 'json' ? 'json'
      : lang === 'yaml' || lang === 'yml' ? 'yaml'
      : 'txt'
    const name = filename || `code.${ext}`
    saveBlob(new Blob([code], { type: 'text/plain' }), name)
  }

  return (
    <div className="my-3 rounded-xl overflow-hidden border border-border/60 bg-base shadow-lg">
      {/* Header bar */}
      <div className="flex items-center justify-between px-3.5 py-2 bg-surface/80 border-b border-border/60">
        <div className="flex items-center gap-2">
          {/* Traffic lights */}
          <div className="flex gap-1.5">
            <span className="w-3 h-3 rounded-full bg-red-500/60" />
            <span className="w-3 h-3 rounded-full bg-yellow-500/60" />
            <span className="w-3 h-3 rounded-full bg-green-500/60" />
          </div>
          <span className={`text-[10px] font-semibold px-1.5 py-0.5 rounded border ${colorClass}`}>
            {label}
          </span>
          {filename && (
            <span className="text-[11px] text-muted font-mono">{filename}</span>
          )}
          {isLong && (
            <span className="text-[10px] text-muted/70">{lines.length} lines</span>
          )}
        </div>

        <div className="flex items-center gap-1">
          {/* Download */}
          <button
            onClick={handleDownload}
            className="flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60 transition-colors"
            title="Download file"
          >
            <FileDownload sx={{ fontSize: 12 }} />
          </button>

          {/* Copy */}
          <button
            onClick={handleCopy}
            className="flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60 transition-colors"
            title="Copy code"
          >
            {copied ? (
              <><Check sx={{ fontSize: 12 }} className="text-green-400" /><span className="text-green-400">Copied!</span></>
            ) : (
              <><ContentCopy sx={{ fontSize: 12 }} /><span>Copy</span></>
            )}
          </button>

          {/* Collapse / Expand */}
          {isLong && (
            <button
              onClick={() => setCollapsed(c => !c)}
              className="flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-muted hover:text-ink hover:bg-overlay/60 transition-colors"
              title={collapsed ? 'Expand' : 'Collapse'}
            >
              {collapsed ? <KeyboardArrowDown sx={{ fontSize: 12 }} /> : <KeyboardArrowUp sx={{ fontSize: 12 }} />}
              <span>{collapsed ? `Expand ${lines.length - COLLAPSE_LINES} more` : 'Collapse'}</span>
            </button>
          )}
        </div>
      </div>

      {/* Code area */}
      <div className="relative">
        <SyntaxHighlighter
          language={lang || 'text'}
          style={theme === 'dark' ? vscDarkPlus : oneLight}
          showLineNumbers
          wrapLines
          lineNumberStyle={{
            minWidth: '2.5em',
            paddingRight: '1em',
            color: 'rgb(var(--c-faint))',
            fontSize: '11px',
            userSelect: 'none',
          }}
          customStyle={{
            margin: 0,
            padding: '1rem',
            background: 'transparent',
            fontSize: '13px',
            lineHeight: '1.6',
            fontFamily: '"JetBrains Mono", "Fira Code", "Cascadia Code", Menlo, monospace',
          }}
        >
          {displayCode}
        </SyntaxHighlighter>

        {/* Fade + expand overlay when collapsed */}
        {isLong && collapsed && (
          <div className="absolute bottom-0 left-0 right-0 h-16 bg-gradient-to-t from-base to-transparent pointer-events-none" />
        )}
      </div>

      {/* Expand bar at bottom */}
      {isLong && collapsed && (
        <button
          onClick={() => setCollapsed(false)}
          className="w-full py-2 text-[12px] text-muted hover:text-ink hover:bg-surface/60 transition-colors border-t border-border/60 flex items-center justify-center gap-1.5"
        >
          <KeyboardArrowDown sx={{ fontSize: 13 }} />
          Show {lines.length - COLLAPSE_LINES} more lines
        </button>
      )}
    </div>
  )
}

/** Drop-in renderer for react-markdown's `code` prop.
 *
 * react-markdown v9 removed the `inline` prop and wraps every fenced or
 * indented block in `pre`. `MarkdownPre` below tells this renderer when it is
 * inside one; backtick code anywhere else is always an inline pill that wraps
 * inside its paragraph or table cell. See `markdownCodeKind`.
 */
export function MarkdownCode({
  className,
  children,
  fenced = false,
  ...props
}: {
  className?: string
  children?: React.ReactNode
  fenced?: boolean
}) {
  const match = /language-(\w+)/.exec(className || '')
  const lang = match ? match[1] : ''
  const code = String(children).replace(/\n$/, '')
  const kind = markdownCodeKind({ fenced, lang, code, pendingLang: PENDING_LANG })

  if (kind === 'mermaid') return <MermaidDiagram code={code} />
  if (kind === 'pending') return <MermaidPendingPlaceholder />
  if (kind === 'block') return <CodeBlock code={code} language={lang} />
  if (code.startsWith('/')) return <PathCode code={code} />

  return (
    <code
      className="px-1.5 py-0.5 rounded-md font-mono border
        text-[12.5px] leading-[1.5] align-baseline whitespace-normal
        break-words [overflow-wrap:anywhere] [box-decoration-break:clone]
        bg-surface text-ink border-border/60"
      {...props}
    >
      {code}
    </code>
  )
}

const INLINE_CODE = `px-1.5 py-0.5 rounded-md font-mono border text-[12.5px] leading-[1.5] align-baseline
  whitespace-normal break-words [overflow-wrap:anywhere] [box-decoration-break:clone] bg-surface border-border/60`

/** An app path in a reply opens on the proposal preview server while one is running. */
function PathCode({ code }: { code: string }) {
  const sessionId = useAppStore(s => s.activeSessions)
  const base = useProposalPreviewStore(s => {
    const status = sessionId ? s.bySession[sessionId] : null
    return status?.state === 'running' ? status.url : null
  })
  const url = proposalPathUrl(base, code)
  if (!url) return <code className={`${INLINE_CODE} text-ink`}>{code}</code>
  return (
    <button type="button" title="Open in the preview of proposed changes" onClick={() => openBrowserTo(url, sessionId)}>
      <code className={`${INLINE_CODE} text-accent underline`}>{code}</code>
    </button>
  )
}

/** react-markdown `pre` renderer: draws its single `code` child as a fenced block. */
export function MarkdownPre({ children }: { children?: React.ReactNode }) {
  const child = React.Children.toArray(children)[0]
  if (!React.isValidElement(child)) return <>{children}</>
  const { className, children: inner } = child.props as { className?: string; children?: React.ReactNode }
  return <MarkdownCode className={className} fenced>{inner}</MarkdownCode>
}
