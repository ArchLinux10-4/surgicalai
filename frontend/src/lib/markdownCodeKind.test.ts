import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { createElement, Children, isValidElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { markdownCodeKind, INLINE_FENCE_MAX_CHARS } from './markdownCodeKind.ts'

const PENDING = '__pending__'
const kind = (o: { fenced: boolean; lang?: string; code: string }) =>
  markdownCodeKind({ fenced: o.fenced, lang: o.lang ?? '', code: o.code, pendingLang: PENDING })

// Same wiring as CodeBlock.tsx (MarkdownCode / MarkdownPre), with markers instead of UI.
function render(md: string): string {
  const Code = ({ className, children, fenced }: any) => {
    const lang = /language-(\w+)/.exec(className || '')?.[1] ?? ''
    const code = String(children).replace(/\n$/, '')
    const k = markdownCodeKind({ fenced: !!fenced, lang, code, pendingLang: PENDING })
    return createElement(k === 'block' ? 'div' : 'code', { 'data-kind': k }, code)
  }
  const Pre = ({ children }: any) => {
    const child = Children.toArray(children)[0]
    if (!isValidElement(child)) return children
    const p = child.props as any
    return createElement(Code, { className: p.className, fenced: true }, p.children)
  }
  return renderToStaticMarkup(
    createElement(ReactMarkdown, { remarkPlugins: [remarkGfm], components: { code: Code, pre: Pre } as any }, md),
  )
}

const LONG = 'frontend/src/components/mobile/MobileChatPanel.tsx:1045–1052, 1135–1142, 1298–1299, 1333–1335, 1371–1373'

describe('markdownCodeKind', () => {
  it('keeps long backtick code inline (the table-cell file lists)', () => {
    assert.ok(LONG.length > INLINE_FENCE_MAX_CHARS)
    assert.equal(kind({ fenced: false, code: LONG }), 'inline')
  })
  it('keeps real blocks as blocks', () => {
    assert.equal(kind({ fenced: true, lang: 'ts', code: 'x' }), 'block')
    assert.equal(kind({ fenced: true, code: 'a\nb' }), 'block')
    assert.equal(kind({ fenced: true, code: LONG }), 'block')
  })
  it('keeps a short unlabeled single-line fence as a pill', () => {
    assert.equal(kind({ fenced: true, code: 'useStore()' }), 'inline')
  })
  it('routes mermaid and pending fences', () => {
    assert.equal(kind({ fenced: true, lang: 'mermaid', code: 'A-->B' }), 'mermaid')
    assert.equal(kind({ fenced: true, lang: PENDING, code: '' }), 'pending')
  })
})

describe('markdown structure through react-markdown', () => {
  it('long inline code in a table cell never becomes a block', () => {
    const html = render(`| A | B |\n|---|---|\n| x | Gate (\`${LONG}\`) end |\n`)
    assert.ok(!/<td[^>]*>(?:(?!<\/td>)[\s\S])*<div/.test(html), html)
    assert.match(html, /<code data-kind="inline">frontend\/src\/components\/mobile/)
  })
  it('long inline code in a paragraph is not a div inside a p', () => {
    const html = render(`See \`${LONG}\` now.`)
    assert.ok(!/<p>[\s\S]*<div/.test(html), html)
  })
  it('fenced and indented blocks still render as blocks', () => {
    assert.match(render('```ts\nconst a = 1\n```'), /data-kind="block"/)
    assert.match(render('```\none\ntwo\n```'), /data-kind="block"/)
    assert.match(render('para\n\n    indented one\n    indented two\n'), /data-kind="block"/)
    assert.match(render('```\n' + LONG + '\n```'), /data-kind="block"/)
  })
  it('short unlabeled fence stays a pill', () => {
    assert.match(render('```\nApp\n```'), /<code data-kind="inline">App/)
  })
})
