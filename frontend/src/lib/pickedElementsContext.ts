import type { BrowserShot, PickedElementRef } from '../stores/appStore'

/** Fold picked-element chips into the outgoing message text at send time
 *  only — the chips themselves never touch the textarea's visible value.
 *
 *  Shared by ChatPanel Send and the context-usage meter so both compose
 *  the same draft string.
 */
export const PICKED_CTX_START = '\n\n<!--PICKED_ELEMENTS_CONTEXT-->\n'
export const PICKED_CTX_END = '\n<!--/PICKED_ELEMENTS_CONTEXT-->'

export function appendPickedElementsContext(
  text: string,
  elements: PickedElementRef[],
  shots: BrowserShot[] = [],
): string {
  if (elements.length === 0 && shots.length === 0) return text
  const blocks = elements.map((el, i) => {
    const snippet = el.outerHTML.length > 800 ? el.outerHTML.slice(0, 800) + '…' : el.outerHTML
    const label = el.elId ? ` id="${el.elId}"` : ''
    const computed = el.computed
      ? `Computed: ${Object.entries(el.computed).slice(0, 12).map(([k, v]) => `${k}: ${v}`).join('; ')}`
      : null
    const react = el.react?.component
      ? `React component: ${el.react.component}${el.react.file ? ` (${el.react.file}${el.react.line ? ':' + el.react.line : ''})` : ''}`
      : null
    const source = el.source?.length
      ? `Source candidates: ${el.source.slice(0, 3).map((hit) => `${hit.file}:${hit.line}`).join(', ')}`
      : null
    const edits = el.styleEdits && Object.keys(el.styleEdits).length
      ? `Style edits: ${Object.entries(el.styleEdits).map(([k, v]) => `${k}: ${v}`).join('; ')}`
      : null
    return [
      `Element ${i + 1}${el.pageUrl ? ` (from ${el.pageUrl})` : ''}: <${el.tag}${label}>`,
      el.cssPath ? `CSS path: ${el.cssPath}` : null,
      react,
      computed,
      source,
      edits,
      '```html',
      snippet,
      '```',
      el.text ? `Visible text: "${el.text.slice(0, 200)}"` : null,
    ].filter(Boolean).join('\n')
  })
  const shotLines = shots.map((shot) => `Browser screenshot attached: ${shot.filename} (${shot.pageUrl})`)
  const body = [blocks.join('\n\n'), shotLines.join('\n')].filter(Boolean).join('\n\n')
  return `${text}${PICKED_CTX_START}${body}${PICKED_CTX_END}`
}
