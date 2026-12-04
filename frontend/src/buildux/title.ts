/** First readable line of a user message, capped at a word boundary. */

export function buildTitle(message: string | null | undefined, max = 72): string {
  const withoutFences = String(message || '').replace(/```[\s\S]*?```/g, ' ')
  const line = withoutFences
    .split(/\r?\n/)
    .map((part) => part.trim())
    .find((part) => part.length > 0) || ''
  const cleaned = line
    .replace(/^#{1,6}\s+/, '')
    .replace(/[*_`]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (cleaned.length <= max) return cleaned
  const cut = cleaned.slice(0, max)
  const space = cut.lastIndexOf(' ')
  const bounded = space > 24 ? cut.slice(0, space) : cut
  return bounded.trimEnd()
}
