/**
 * Turn a live edit card into the same hunk shape the backend sends.
 * `rowsFor` in LiveEditCard.tsx is not exported; this repeats that rule
 * with the exported diff helpers, then drops `pending` rows while writing.
 */
import { liveDiff, splitLines, type DiffRow } from '../lib/liveDiff.ts'
import type { BuildHunk, HunkRow } from './types.ts'

export interface LiveCardInput {
  mode: string
  status: 'writing' | 'done' | 'dropped'
  original: string | null
  oldCode: string
  newCode: string
  startLine: number | null
}

interface Marked {
  t: HunkRow['t']
  o: number | null
  n: number | null
  x: string
  change: boolean
}

export function rowsForLive(card: LiveCardInput): DiffRow[] {
  const writing = card.status === 'writing'
  if (card.mode === 'snippet' && writing) {
    return [
      ...splitLines(card.oldCode).map((text) => ({ type: 'removed' as const, text })),
      ...splitLines(card.newCode).map((text) => ({ type: 'added' as const, text })),
    ]
  }
  const original = card.mode === 'snippet'
    ? splitLines(card.oldCode)
    : card.original == null
      ? null
      : splitLines(card.original)
  const partialTail = writing && card.newCode.length > 0 && !card.newCode.endsWith('\n')
  return liveDiff(original, splitLines(card.newCode), !writing, partialTail)
    .filter((row) => !(writing && row.type === 'pending'))
}

function markRows(rows: DiffRow[], startLine: number | null, originalIsNull: boolean): Marked[] {
  if (originalIsNull) {
    return rows
      .filter((row) => row.type === 'added')
      .map((row, index) => ({ t: 'add' as const, o: null, n: index + 1, x: row.text, change: true }))
  }
  const out: Marked[] = []
  let oldCursor = startLine ?? 1
  let newCursor = startLine ?? 1
  const number = startLine != null
  for (const row of rows) {
    if (row.type === 'pending') continue
    if (row.type === 'removed' || row.type === 'same') {
      const o = number && row.origLine != null
        ? startLine + row.origLine - 1
        : row.origLine != null
          ? row.origLine
          : number
            ? oldCursor
            : null
      if (row.type === 'removed') {
        out.push({ t: 'del', o, n: null, x: row.text, change: true })
        if (o != null) oldCursor = o + 1
      } else {
        const n = number ? newCursor : null
        out.push({ t: 'ctx', o, n, x: row.text, change: false })
        if (o != null) oldCursor = o + 1
        if (number) newCursor += 1
      }
    } else if (row.type === 'added') {
      const n = number ? newCursor : null
      out.push({ t: 'add', o: null, n, x: row.text, change: true })
      if (number) newCursor += 1
    }
  }
  return out
}

export function splitHunks(rows: Marked[], context: number): BuildHunk[] {
  const changes = rows.map((row, index) => (row.change ? index : -1)).filter((index) => index >= 0)
  if (changes.length === 0) return []
  const ranges: Array<[number, number]> = []
  for (const index of changes) {
    const lo = Math.max(0, index - context)
    const hi = Math.min(rows.length - 1, index + context)
    const last = ranges[ranges.length - 1]
    if (last && lo <= last[1] + 1) last[1] = Math.max(last[1], hi)
    else ranges.push([lo, hi])
  }
  return ranges.map(([lo, hi], hunkIndex) => {
    const slice: HunkRow[] = rows.slice(lo, hi + 1).map((row) => ({ t: row.t, o: row.o, n: row.n, x: row.x }))
    if (hunkIndex > 0) {
      const skipped = lo - (ranges[hunkIndex - 1][1] + 1)
      if (skipped > 0) {
        slice.unshift({ t: 'ctx', o: null, n: null, x: `⋯ ${skipped} unchanged lines`, elide: skipped })
      }
    }
    const oldStart = slice.find((row) => row.o != null)?.o ?? 0
    const newStart = slice.find((row) => row.n != null)?.n ?? 1
    return { oldStart, newStart, rows: slice }
  })
}

export function liveCardToHunks(card: LiveCardInput, context = 2): BuildHunk[] {
  const originalIsNull = card.mode !== 'snippet' && card.original == null && !(card.mode === 'snippet' && card.status === 'writing')
  const marked = markRows(rowsForLive(card), card.startLine, originalIsNull && card.mode !== 'snippet')
  return splitHunks(marked, context)
}

export function hunkFromEvent(hunk: {
  old_start?: number
  new_start?: number
  rows?: Array<{ t?: string; o?: number | null; n?: number | null; x?: string }>
} | null | undefined): BuildHunk {
  const rows = Array.isArray(hunk?.rows) ? hunk.rows : []
  return {
    oldStart: typeof hunk?.old_start === 'number' ? hunk.old_start : 0,
    newStart: typeof hunk?.new_start === 'number' ? hunk.new_start : 1,
    rows: rows.map((row) => ({
      t: row?.t === 'add' || row?.t === 'del' ? row.t : 'ctx',
      o: typeof row?.o === 'number' ? row.o : null,
      n: typeof row?.n === 'number' ? row.n : null,
      x: String(row?.x ?? ''),
    })),
  }
}

export function countHunkRows(hunks: BuildHunk[]): { added: number; removed: number } {
  let added = 0
  let removed = 0
  for (const hunk of hunks) {
    for (const row of hunk.rows) {
      if (row.elide) continue
      if (row.t === 'add') added += 1
      else if (row.t === 'del') removed += 1
    }
  }
  return { added, removed }
}
