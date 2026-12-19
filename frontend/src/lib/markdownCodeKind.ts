/**
 * Decide how one markdown code element is drawn.
 *
 * Only a fenced or indented block (react-markdown wraps it in `pre`) can be
 * a block. Backtick code inside a sentence or table cell is always inline,
 * however long: a long file list such as `a.tsx:10–20, b.tsx:30–40` must wrap
 * in its cell, not turn into a wide card that stretches the table.
 */
export const INLINE_FENCE_MAX_CHARS = 80

export type MarkdownCodeKind = 'mermaid' | 'pending' | 'block' | 'inline'

export function markdownCodeKind(opts: {
  fenced: boolean
  lang: string
  code: string
  pendingLang: string
}): MarkdownCodeKind {
  if (opts.lang === 'mermaid') return 'mermaid'
  if (opts.lang === opts.pendingLang) return 'pending'
  if (!opts.fenced) return 'inline'
  if (opts.lang) return 'block'
  const singleShort = !opts.code.includes('\n') && opts.code.length < INLINE_FENCE_MAX_CHARS
  return singleShort ? 'inline' : 'block'
}
