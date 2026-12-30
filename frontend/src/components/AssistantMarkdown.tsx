import { memo, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkBreaks from 'remark-breaks'
import { MarkdownCode, MarkdownPre } from './CodeBlock'
import { prepareAssistantMarkdown } from '../lib/prepareAssistantMarkdown'
import { parsePlanLink } from '../lib/planLink'
import { openPlanById } from '../lib/openPlan'
import { useOffline } from '../lib/useOffline'

export type AssistantDensity = 'chat' | 'compact'

const plugins = [remarkGfm, remarkBreaks]

function useThrottledText(value: string, active: boolean, ms = 80) {
  const [shown, setShown] = useState(value)
  const latest = useRef(value)
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null)
  const lastFlush = useRef(0)
  latest.current = value

  useEffect(() => {
    if (!active) {
      if (pending.current) {
        clearTimeout(pending.current)
        pending.current = null
      }
      setShown(value)
      return
    }
    if (pending.current) return
    const wait = Math.max(0, ms - (Date.now() - lastFlush.current))
    pending.current = setTimeout(() => {
      pending.current = null
      lastFlush.current = Date.now()
      setShown(latest.current)
    }, wait)
  }, [value, active, ms])

  useEffect(() => {
    return () => {
      if (pending.current) clearTimeout(pending.current)
    }
  }, [])

  return shown
}

/** Offline, a remote image is shown as a link: loading it would send a request. */
function MarkdownImage({ src, alt, title }: { src?: string; alt?: string; title?: string }) {
  const offline = useOffline()
  if (offline && src && !/^(data|blob):/i.test(src)) {
    return (
      <a href={src} target="_blank" rel="noopener noreferrer" title={src} className="text-accent underline underline-offset-2">
        [image: {alt || src}]
      </a>
    )
  }
  return <img src={src} alt={alt} title={title} />
}

function markdownComponents(compact: boolean) {
  const body = compact
    ? 'text-[13px] leading-relaxed text-ink'
    : 'text-[15px] leading-[1.65] text-ink'
  return {
    code: MarkdownCode as any,
    pre: MarkdownPre as any,
    img: MarkdownImage as any,
    h1: ({ children }: any) => (
      <h1 className="text-lg font-bold text-ink mt-5 mb-2">{children}</h1>
    ),
    h2: ({ children }: any) => (
      <h2 className="text-base font-bold text-ink mt-4 mb-1.5">{children}</h2>
    ),
    h3: ({ children }: any) => (
      <h3 className="text-sm font-semibold text-ink mt-3 mb-1">{children}</h3>
    ),
    p: ({ children }: any) => (
      <p className={`${body} mb-3 last:mb-0`}>{children}</p>
    ),
    ul: ({ children }: any) => (
      <ul className="my-2 list-disc space-y-1 pl-5 marker:text-accent/80">{children}</ul>
    ),
    ol: ({ children }: any) => (
      <ol className="my-2 list-decimal space-y-1 pl-5 marker:text-muted">{children}</ol>
    ),
    li: ({ children }: any) => (
      <li className={`${body} pl-1 [&>p]:mb-1 [&>p:last-child]:mb-0`}>{children}</li>
    ),
    blockquote: ({ children }: any) => (
      <blockquote className={`my-3 pl-4 border-l-2 border-accent/50 text-muted italic ${body}`}>{children}</blockquote>
    ),
    strong: ({ children }: any) => (
      <strong className="font-semibold text-ink">{children}</strong>
    ),
    em: ({ children }: any) => (
      <em className="italic">{children}</em>
    ),
    a: ({ children, href }: any) => {
      const planId = parsePlanLink(href)
      if (planId) {
        return (
          <button
            type="button"
            className="text-accent underline underline-offset-2 hover:text-accent/80"
            onClick={() => { void openPlanById(planId) }}
          >
            {children}
          </button>
        )
      }
      return (
        <a href={href} target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-2 hover:text-accent/80">{children}</a>
      )
    },
    hr: () => <hr className="my-4 border-border/50" />,
    table: ({ children }: any) => (
      <div className="my-3 overflow-x-auto rounded-lg border border-border/60">
        <table className="w-full text-sm">{children}</table>
      </div>
    ),
    thead: ({ children }: any) => <thead className="bg-surface/80">{children}</thead>,
    th: ({ children }: any) => (
      <th className="px-3 py-2 align-bottom text-left text-xs font-semibold text-ink uppercase tracking-wide">{children}</th>
    ),
    td: ({ children }: any) => (
      <td className="px-3 py-2 align-top text-ink text-sm border-t border-border/40 break-words">{children}</td>
    ),
  }
}

const CHAT_COMPONENTS = markdownComponents(false)
const COMPACT_COMPONENTS = markdownComponents(true)

const MarkdownBody = memo(function MarkdownBody({
  text,
  streaming,
  density,
}: {
  text: string
  streaming: boolean
  density: AssistantDensity
}) {
  const source = prepareAssistantMarkdown(text, { streaming })
  if (!source) return null
  return (
    <ReactMarkdown remarkPlugins={plugins} components={density === 'compact' ? COMPACT_COMPONENTS : CHAT_COMPONENTS}>
      {source}
    </ReactMarkdown>
  )
})

export function AssistantMarkdown({
  text,
  streaming = false,
  density = 'chat',
}: {
  text: string
  streaming?: boolean
  density?: AssistantDensity
}) {
  const live = useThrottledText(text || '', streaming)
  const source = streaming ? live : (text || '')
  if (!source && !streaming) return null
  return (
    <div className={`assistant-prose break-words ${density === 'compact' ? 'assistant-prose-compact' : ''} ${streaming ? 'is-streaming' : ''}`}>
      <MarkdownBody text={source} streaming={streaming} density={density} />
    </div>
  )
}
