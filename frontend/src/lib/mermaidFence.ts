export const PENDING_LANG = 'mermaid-pending'

/** If text ends inside an unclosed ```mermaid fence, return the text before it. */
export function splitOpenMermaid(text: string): { before: string; open: boolean } {
  const re = /```mermaid[^\n]*\n/g
  let last = -1
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) last = m.index
  if (last < 0) return { before: text, open: false }
  const rest = text.slice(last)
  const newlineIdx = rest.indexOf('\n')
  const afterOpen = newlineIdx >= 0 ? rest.slice(newlineIdx + 1) : ''
  const closed = /\n```[ \t]*(\n|$)/.test(afterOpen)
  return closed ? { before: text, open: false } : { before: text.slice(0, last), open: true }
}