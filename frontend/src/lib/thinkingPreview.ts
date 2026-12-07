const ROUND_SEPARATOR = /\n\n---\n\n/g

/** The most recent slice of thinking text, cleaned for a two-line preview. */
export function thinkingPreview(text: string, maxChars = 360): string {
  if (!text) return ''
  const tail = text.length > maxChars * 4 ? text.slice(-maxChars * 4) : text
  const clean = tail
    .replace(ROUND_SEPARATOR, '\n')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*|__|`/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{2,}/g, '\n')
    .trim()
  if (clean.length <= maxChars) return clean
  const cut = clean.slice(-maxChars)
  const firstSpace = cut.search(/\s/)
  return firstSpace > -1 && firstSpace < 40 ? cut.slice(firstSpace + 1) : cut
}