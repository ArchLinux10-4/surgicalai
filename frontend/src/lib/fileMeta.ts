/** Second line under a session-file name. */
export function fileMetaLabel(lines: number, symbolCount: number): string {
  if (!lines || lines <= 0) return ''
  const linePart = lines === 1 ? '1 line' : `${lines} lines`
  if (symbolCount > 0) return `${linePart} · ${symbolCount} symbols`
  return linePart
}
